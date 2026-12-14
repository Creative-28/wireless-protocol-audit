"""Contract tests for protocol scope, source checks and independent case evidence."""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from protocol_audit.__main__ import main
from protocol_audit.benchmark import benchmark
from protocol_audit.case_reports import case_results, empty_mapping
from protocol_audit.conformance import SAMPLES, catalog, declaration, load_headers, protocol_name
from protocol_audit.lwip_test import IGMP, _junit
from protocol_audit.project_verification import junit_results


class BenchmarkTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.profiles = catalog()["protocols"]
        self.mapping = self.root / "bindings.json"

    def test_bibliographic_scope_and_aliases(self):
        self.assertEqual({name: len(row["cases"]) for name, row in self.profiles.items()},
                         {"Babel": 10, "BFD": 14, "RIPng": 2, "NHRP": 10, "DHCPv4": 4, "IGMP": 7})
        self.assertEqual(sorted(row["id"] for row in empty_mapping(self.profiles)), list(range(1, 48)))
        self.assertEqual(protocol_name("dhcp", self.profiles), "DHCPv4")
        self.assertEqual(protocol_name("RIPNG", self.profiles), "RIPng")
        with self.assertRaises(ValueError):
            protocol_name("unknown", self.profiles)

    def test_only_unique_literal_values_are_assessed(self):
        self.assertEqual(declaration("/*\n#define X 7\n*/\n#define X 0x11U // ok", "X"), (4, 17))
        self.assertEqual(declaration("    X = 20,", "X"), (1, 20))
        for header in ("// #define X 7", "#define X 1\n#define X 2", "#define X (2+3)", "#define X_MORE 3"):
            self.assertIsNone(declaration(header, "X")[1])

    @unittest.skipUnless(SAMPLES.exists(), "Local RFCAudit sample folder unavailable")
    def test_real_sources_and_quotes_do_not_count_as_case_coverage(self):
        result = benchmark(self.root, require_coverage=True)
        self.assertEqual(result["status"], "coverage_incomplete")
        self.assertTrue(result["failed"])
        self.assertEqual(result["constants_passed"], 19)
        self.assertEqual(result["runtime_checks"], 0)
        self.assertEqual(result["paired_cases"], 0)
        self.assertEqual(result["reports_passed"], 0)
        path = Path(result["path"])
        self.assertEqual(len(json.loads((path / "case_map.json").read_bytes())), 47)
        self.assertFalse((self.root / "experience.sqlite3").exists())

    @unittest.skipUnless(SAMPLES.exists(), "Local RFCAudit sample folder unavailable")
    def test_checkout_distinguishes_inconsistent_and_ambiguous_constants(self):
        profile = self.profiles["RIPng"]
        headers = load_headers(SAMPLES, catalog(), {"RIPng": profile}, None)
        path, = headers
        header = self.root / path
        header.parent.mkdir()
        spec = profile["rules"][0]
        header.write_text(f"#define {spec['symbol']} 0\n", encoding="utf-8")
        result = benchmark(self.root, protocol="ripng", checkout=self.root)
        self.assertEqual(result["status"], "checks_failed")
        report = json.loads((Path(result["path"]) / "report.json").read_bytes())
        self.assertEqual([r["status"] for r in report["protocols"]["RIPng"]["rules"]],
                         ["failed", "unresolved", "unresolved"])
        with self.assertRaises(ValueError):
            benchmark(self.root, protocol="RIPng", checkout=self.root, runtime=True)

    def test_igmp_groups_serialize_to_junit(self):
        values = {group: dict(zip(IGMP.fields, expected)) for group, expected in IGMP.expected.items()}
        xml = self.root / "igmp.xml"
        self.assertEqual(_junit(values, xml, IGMP), [])
        results, _ = junit_results(xml)
        self.assertEqual(len(results), 8)
        self.assertEqual(results["IgmpMembership.interface_b::idle_member"], "passed")

    def xml(self, name, failures=(), *, missing=()):
        cases = "".join(
            f'<testcase name="{case}">' + ("<failure/>" if case in failures else "") + "</testcase>"
            for case in ("one", "two", "control") if case not in missing
        )
        (self.root / name).write_text(f"<testsuite>{cases}</testsuite>", encoding="utf-8")

    def binding(self, number=1, targets=("one",), name="Babel", after="after.xml"):
        return {"id": number, "protocol": name, "baseline_junit": "before.xml",
                "candidate_junit": after, "targets": list(targets)}

    def evaluate(self, *rows):
        self.mapping.write_text(json.dumps(rows), encoding="utf-8")
        return case_results(self.profiles, self.mapping)

    def test_unbound_and_unpaired_are_not_passes(self):
        self.xml("before.xml", ["one"])
        result = self.evaluate(self.binding(after=None), self.binding(2, ["two"], after=None))
        self.assertEqual(result[1]["status"], "baseline_failed")
        self.assertEqual(result[2]["status"], "not_reproduced")
        self.assertEqual(result[3]["status"], "not_covered")
        self.assertEqual(self.evaluate(*empty_mapping(self.profiles)), case_results(self.profiles, None))

    def test_shared_reports_score_each_case_and_all_controls(self):
        self.xml("before.xml", ["one"])
        self.xml("after.xml")
        rows = [self.binding(), self.binding(2, ["two"])]
        result = self.evaluate(*rows)
        self.assertEqual(result[1]["status"], "reports_passed")
        self.assertEqual(result[2]["status"], "not_reproduced")
        self.xml("after.xml", ["control"])
        self.assertEqual(self.evaluate(*rows)[1]["status"], "regression_failed")
        self.xml("after.xml", missing=["one"])
        self.assertEqual(self.evaluate(*rows)[1]["status"], "incomplete")

    def test_unknown_mismatched_and_repeated_bindings_rejected(self):
        self.xml("before.xml", ["one"])
        self.xml("after.xml")
        self.xml("copy.xml", ["one"])
        row = self.binding()
        for group in ([self.binding(48)], [self.binding(37)], [row, row], [row, self.binding(2)],
                      [self.binding(targets=[])], [row, {**self.binding(2), "baseline_junit": "copy.xml"}]):
            with self.subTest(group=group), self.assertRaises(ValueError):
                self.evaluate(*group)

    @unittest.skipUnless(SAMPLES.exists(), "Local RFCAudit sample folder unavailable")
    def test_external_suite_never_substitutes_for_case_evidence(self):
        self.xml("project.xml")
        path = self.root / "project.xml"
        result = benchmark(self.root, protocol="BFD", suites=[f"bfd={path}"])
        self.assertEqual(result["external_passed"], 3)
        self.assertEqual(result["paired_cases"], 0)
        self.assertEqual(result["reports_passed"], 0)
        self.xml("project.xml", failures=["two"])
        result = benchmark(self.root, protocol="BFD", suites=[f"BFD={path}"])
        self.assertEqual(result["status"], "checks_failed")
        with self.assertRaisesRegex(ValueError, "same JUnit"):
            benchmark(self.root, suites=[f"BFD={path}", f"Babel={path}"])

    @unittest.skipUnless(SAMPLES.exists(), "Local RFCAudit sample folder unavailable")
    def test_runtime_build_errors_are_retained_and_not_scored_as_passes(self):
        with patch("protocol_audit.benchmark.run_lwip_tests", side_effect=ValueError("compiler unavailable")):
            result = benchmark(self.root, runtime=True)
        self.assertEqual(result["status"], "runtime_error")
        self.assertTrue(result["failed"])
        report = json.loads((Path(result["path"]) / "report.json").read_bytes())
        self.assertEqual(report["protocols"]["IGMP"]["runtime"]["status"], "error")
        self.assertEqual(report["protocols"]["DHCPv4"]["runtime"]["status"], "error")
        self.assertEqual(report["protocols"]["BFD"]["runtime"]["status"], "no_adapter")

    @unittest.skipUnless(SAMPLES.exists(), "Local RFCAudit sample folder unavailable")
    def test_cli_strict_scope_and_reusable_mapping(self):
        command = ["--output", str(self.root), "check", "--protocol", "ripng", "--require-coverage"]
        with redirect_stdout(io.StringIO()):
            self.assertEqual(main(command), 1)
        self.xml("before.xml", ["one", "two"])
        self.xml("after.xml")
        self.mapping.write_text(json.dumps([self.binding(25, name="RIPng"),
                                            self.binding(26, ["two"], "RIPng")]), encoding="utf-8")
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(main(command + ["--evidence", str(self.mapping)]), 0)
        result = json.loads(output.getvalue())
        self.assertEqual(result["reports_passed"], 2)
        out = Path(result["path"])
        self.assertEqual(case_results(self.profiles, out / "case_map.json")[25]["status"], "reports_passed")
        self.assertFalse((self.root / "experience.sqlite3").exists())
