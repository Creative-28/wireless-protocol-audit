"""Check project evidence, retrieval isolation and feedback on reused corrections."""

import json
import tempfile
import unittest
from contextlib import closing
from dataclasses import replace
from hashlib import sha256
from pathlib import Path

from protocol_audit.experience_agent import ExperienceAgent, ExperienceScope


SCOPE = ExperienceScope("TestProtocol", "rfc99999:3.2", "field_handling", sha256(b"Limits").hexdigest())


def reports(case, passed=True, used=None):
    status = "verified" if passed else "verification_failed"
    revision = {"case_id": case, "status": status, "candidate_sha256": sha256(case.encode()).hexdigest()}
    audit = {"case_id": case, "protocol": SCOPE.protocol, "rule_id": SCOPE.rule_id}
    repair = {**revision, "file": "limits.c", "experience_id": used,
              "experience_summary": {"lesson": "文" * 250}}
    verification = {**revision, "checks": [{"check": "target_passes_on_candidate", "passed": passed}]}
    return audit, repair, verification


class ExperienceAgentTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = ExperienceAgent(Path(directory.name) / "experience.sqlite3")

    def test_archive_keeps_reports_but_search_returns_only_a_summary(self):
        audit, repair, evidence = reports("a")
        self.assertTrue(self.store.archive_project(SCOPE, audit, repair, evidence))
        self.assertFalse(self.store.archive_project(SCOPE, audit, repair, evidence))
        with closing(self.store.connect()) as db:
            row = db.execute("SELECT audit_report, repair_report FROM experiences").fetchone()
            self.assertEqual(json.loads(row["audit_report"]), audit)
            self.assertEqual(json.loads(row["repair_report"]), {**repair, "verification": evidence})
        reader = ExperienceAgent(self.store.path, read_only=True)
        self.assertEqual(reader.count(), 1)
        self.assertEqual(reader.search("a"), [])
        self.assertEqual(reader.search(scope=replace(SCOPE, model_version="other")), [])
        summary, = reader.search(scope=SCOPE, include_evidence=True)
        self.assertEqual(summary["lesson"], "文" * 240)
        self.assertEqual(summary["passed_checks"], ["target_passes_on_candidate"])
        self.assertNotIn("audit_report", summary)
        self.assertNotIn("repair_report", summary)

    def test_feedback_changes_ranking_without_counting_a_retry_twice(self):
        for case in ("a", "b"):
            self.store.archive_project(SCOPE, *reports(case))
        self.assertFalse(self.store.archive_project(SCOPE, *reports("c", passed=False, used="a")))
        self.assertEqual(self.store.count(), 2)
        self.assertEqual(self.store.search(limit=1)[0]["case_id"], "b")
        self.assertTrue(self.store.archive_project(SCOPE, *reports("c", used="a")))
        best, = self.store.search(limit=1)
        self.assertEqual(best["case_id"], "a")
        self.assertEqual((best["prior_uses"], best["successful_uses"]), (1, 1))
        self.assertAlmostEqual(best["score"], 2 / 3)

    def test_non_project_rows_remain_in_existing_databases_but_cannot_be_reused(self):
        self.store.archive_project(SCOPE, *reports("a"))
        self.store.archive_project(SCOPE, *reports("b"))
        with closing(self.store.connect()) as db, db:
            db.execute("UPDATE experiences SET strategy = 'other', repair_report = '{}' WHERE case_id = 'b'")
        reader = ExperienceAgent(self.store.path, read_only=True)
        self.assertEqual(reader.count(), 1)
        self.assertEqual([row["case_id"] for row in reader.search(include_evidence=True)], ["a"])
        with self.assertRaisesRegex(ValueError, "scope"):
            self.store.archive_project(SCOPE, *reports("c", used="b"))
        with closing(reader.connect()) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM experiences").fetchone()[0], 2)

    def test_inconsistent_reports_cannot_affect_the_library(self):
        audit, repair, evidence = reports("a")
        for change in ({"case_id": "b"}, {"candidate_sha256": "mismatch"},
                       {"status": "verification_failed"}, {"checks": []}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.store.archive_project(SCOPE, audit, repair, {**evidence, **change})
        self.assertEqual(self.store.count(), 0)
