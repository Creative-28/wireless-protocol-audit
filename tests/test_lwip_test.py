"""Check the pinned lwIP inputs and the interface between the C suite and verification."""

import tempfile
import unittest
from pathlib import Path

from protocol_audit.lwip_test import (
    CORE_FILES, DEFAULT_ARCHIVE, DEFAULT_SOURCE, EXPECTED, FIELDS,
    _dependencies, _junit, run_lwip_tests,
)
from protocol_audit.project_verification import junit_results


class LwipTestTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    @unittest.skipUnless(DEFAULT_ARCHIVE.is_file(), "pinned lwIP archive not available")
    def test_dependencies_match_the_submitted_file(self):
        original = _dependencies(DEFAULT_ARCHIVE, self.root)
        self.assertEqual(original, DEFAULT_SOURCE.read_bytes())
        self.assertTrue(all((self.root / src).is_file() for src in CORE_FILES))
        self.assertFalse((self.root / "src/core/ipv4/dhcp.c").exists())

    def test_wrong_archive_is_rejected_before_extraction(self):
        archive = self.root / "lwip.zip"
        archive.write_bytes(b"not the pinned commit")
        with self.assertRaisesRegex(ValueError, "pinned"):
            _dependencies(archive, self.root)
        self.assertFalse((self.root / "src").exists())

    def test_junit_reports_measured_differences_and_rejects_missing_data(self):
        values = {period: dict(zip(FIELDS, row)) for period, row in EXPECTED.items()}
        path = self.root / "suite.xml"
        values["8h"]["default_t1"] += 1
        self.assertEqual(_junit(values, path), ["DhcpAck.8h::default_t1"])
        messages = {}
        results, _ = junit_results(path, messages=messages)
        self.assertEqual(len(results), 15)
        self.assertEqual(results["DhcpAck.8h::default_t1"], "failure")
        self.assertEqual(messages["DhcpAck.8h::default_t1"], "expected 14400 seconds, got 14401")
        del values["8h"]["lease"]
        with self.assertRaisesRegex(ValueError, "Incomplete"):
            _junit(values, path)

    def test_candidate_execution_requires_an_explicit_target(self):
        with self.assertRaisesRegex(ValueError, "target-test"):
            run_lwip_tests(self.root, run=self.root)
