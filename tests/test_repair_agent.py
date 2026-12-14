"""Regression tests for independent repair, evidence reuse and local patch constraints."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from protocol_audit.model_agents import ModelAgents
from protocol_audit.model_client import ModelClient, ModelError
from protocol_audit.project_verification import verify_review
from protocol_audit.repair_agent import select_finding
from protocol_audit.review import repair_review, review_submission, revise_review

QUOTE = "The value must be positive."


class RepairAgentTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.workspace = self.root / "out"
        self.source = self.root / "parser.py"
        self.original = "# 参数\r\ndef value():\r\n    return 0\r\n\r\n# end"
        self.source.write_bytes(self.original.encode())
        self.rfc = self.root / "rfc99999.txt"
        self.rfc.write_text(f"1.2 Values\n{QUOTE}", encoding="utf-8")
        self.agents = ModelAgents(ModelClient("https://example.test/v1", "unit-test"))
        self.requests = []
        self.replacement = "    return 1"
        self.failure = None
        stub = patch.object(ModelClient, "send", side_effect=self.respond)
        stub.start()
        self.addCleanup(stub.stop)

    def respond(self, request):
        payload = json.loads(request.data)
        name = payload["tool_choice"]["function"]["name"]
        context = json.loads(payload["messages"][-1]["content"])
        self.requests.append((name, context))
        if name == self.failure:
            raise ModelError("connection interrupted")
        replies = {
            "select_review_window": {"id": "w1", "reason": "source"},
            "assess_source": {
                "status": "potential_deviation", "problem_type": "field_handling",
                "reason": "zero", "rfc_quote": QUOTE, "first_line": "3", "last_line": "3",
            },
            "propose_correction": {
                "decision": "candidate", "replacement": self.replacement, "reason": "positive",
                "experience_id": "",
            },
            "draft_experience_note": {"lesson": "Check the documented range."},
        }
        function = {"name": name, "arguments": json.dumps(replies[name])}
        return {"choices": [{"message": {"tool_calls": [{"type": "function", "function": function}]}}]}

    def review(self, **kwargs):
        return review_submission(self.workspace, self.source, self.rfc, "1.2", "Protocol", self.agents, **kwargs)

    def test_resume_after_interruption_preserves_original_and_byte_offsets(self):
        self.failure = "propose_correction"
        with self.assertRaisesRegex(ModelError, "Review directory"):
            self.review()
        prior, = (self.workspace / "reviews").iterdir()
        self.failure = None
        self.requests.clear()
        self.replacement = "    # " + "x" * 620 + "\n    return 1"
        got = repair_review(self.workspace, prior, self.agents, top_k=0, finding_index=1)
        run = Path(got["path"])
        self.assertNotEqual(run, prior)
        self.assertEqual([n for n, _ in self.requests], ["propose_correction", "draft_experience_note"])
        context = self.requests[0][1]
        self.assertEqual(context["before"] + context["block"] + context["after"], self.original)
        self.assertEqual(context["shortlist"], [])
        expected = self.original.replace("    return 0", self.replacement.replace("\n", "\r\n"))
        self.assertEqual((run / "candidate" / self.source.name).read_bytes(), expected.encode())
        self.assertEqual(self.source.read_bytes(), self.original.encode())
        self.assertFalse((prior / "candidate.patch").exists())
        self.assertFalse((self.workspace / "experience.sqlite3").exists())

    def test_audit_only_then_refuse_wrong_finding_or_changed_source(self):
        got = self.review(audit_only=True)
        run = Path(got["path"])
        self.assertEqual(got["finding_indices"], [1])
        self.assertFalse((run / "repair_report.json").exists())
        with self.assertRaisesRegex(ValueError, "position"):
            repair_review(self.workspace, run, self.agents, finding_index=2)
        self.source.write_bytes(b"# updated")
        with self.assertRaisesRegex(ValueError, "source changed"):
            repair_review(self.workspace, run, self.agents)
        self.assertEqual(len(self.requests), 2)

    def test_refuse_invalid_and_overlong_replacements_without_staging(self):
        for replacement in ("    return 0", "    return (", "\x60\x60\x60python\nreturn 1",
                            "    # comment\n" * 25, "    return \x00"):
            with self.subTest(replacement=replacement):
                self.replacement = replacement
                got = self.review()
                self.assertEqual(got["repair_status"], "needs_review")
                self.assertFalse((Path(got["path"]) / "candidate.patch").exists())

    def test_revise_carries_failures_and_rejects_nonconsecutive_repeats(self):
        before = self.root / "before.xml"
        after = self.root / "after.xml"
        suite = '<testsuite><testcase name="target">{}</testcase><testcase name="control"/></testsuite>'
        before.write_text(suite.format("<failure/>"), encoding="utf-8")
        after.write_text(suite.format('<failure message="value out of range"/>'), encoding="utf-8")
        got = self.review()
        for value in (2, 1):
            run = Path(got["path"])
            candidate = run / "candidate" / self.source.name
            verified = verify_review(self.workspace, run, candidate, before, after, "target")
            self.assertFalse(verified["archived"])
            self.replacement = f"    return {value}"
            got = revise_review(self.workspace, run, self.agents)
        self.assertEqual(got["repair_status"], "needs_review")
        feedback = self.requests[-1][1]["previous_attempt"]
        self.assertEqual(feedback["candidate_failures"][0]["message"], "value out of range")
        self.assertEqual(feedback["target_test"], "target")
        self.assertNotIn("rejected_candidates", feedback)
        self.assertIn("repeats", got["reason"])

    def test_stale_patch_stops_retry_before_contacting_the_model(self):
        run = Path(self.review()["path"])
        before = self.root / "before.xml"
        before.write_text('<testsuite><testcase name="target"><failure/></testcase>'
                          '<testcase name="control"/></testsuite>', encoding="utf-8")
        verify_review(self.workspace, run, run / "candidate" / self.source.name, before, before, "target")
        (run / "candidate.patch").write_bytes(b"changed")
        self.requests.clear()
        with self.assertRaisesRegex(ValueError, "patch changed"):
            revise_review(self.workspace, run, self.agents)
        self.assertEqual(self.requests, [])

    def test_skip_wide_finding_by_default_and_allow_explicit_selection(self):
        wide = {"status": "potential_deviation", "first_line": "1", "last_line": "20"}
        local = {**wide, "first_line": "19"}
        self.assertEqual(select_finding([wide, local]), 2)
        self.assertEqual(select_finding([wide, local], 1), 1)
        self.assertIsNone(select_finding([{"status": "insufficient_evidence"}]))
