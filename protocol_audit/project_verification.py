"""Verify a staged source correction using the submitted project's test evidence."""

import hashlib
import json
from pathlib import Path
from xml.etree import ElementTree

from .experience_agent import ExperienceScope
from .pipeline import make_experience_agent, write_report
from .submission import resolve_review


def junit_results(path: Path) -> tuple[dict[str, str], str]:
    data = path.read_bytes()
    root = ElementTree.fromstring(data)
    results = {}
    for node in root.iter():
        if node.tag.rsplit("}", 1)[-1] != "testcase":
            continue
        name = node.get("name")
        group = node.get("classname")
        if not name:
            raise ValueError(f"A JUnit test case in {path.name} has no name.")
        test_id = f"{group}::{name}" if group else name
        if test_id in results:
            raise ValueError(f"Duplicate JUnit test ID in {path.name}: {test_id}")
        statuses = {child.tag.rsplit("}", 1)[-1] for child in node}
        results[test_id] = next((status for status in ("error", "failure", "skipped") if status in statuses), "passed")
    if not results:
        raise ValueError(f"No test cases were found in {path.name}.")
    return results, hashlib.sha256(data).hexdigest()


def verify_review(
    workspace: Path, run_path: Path, tested_file: Path,
    baseline_junit: Path, candidate_junit: Path, target: str,
) -> dict:
    run_path = resolve_review(workspace, run_path)
    audit = json.loads((run_path / "audit_report.json").read_bytes())
    repair = json.loads((run_path / "repair_report.json").read_bytes())
    if repair["status"] not in ("pending_verification", "verification_failed", "verified"):
        raise ValueError("This review has no staged candidate.")

    candidate = (run_path / repair["candidate_path"]).resolve()
    if not candidate.is_relative_to(run_path / "candidate"):
        raise ValueError("The staged candidate path is outside the review's candidate folder.")
    expected_hash = repair["candidate_sha256"]
    if hashlib.sha256(candidate.read_bytes()).hexdigest() != expected_hash:
        raise ValueError("The staged candidate changed. Start a new review before verifying.")
    tested_hash = hashlib.sha256(tested_file.read_bytes()).hexdigest()
    if tested_hash != expected_hash:
        raise ValueError("The tested source file does not match the staged candidate.")

    before, baseline_hash = junit_results(baseline_junit)
    after, candidate_hash = junit_results(candidate_junit)
    controls = sorted(test_id for test_id, status in before.items() if status == "passed")
    regressed = [test_id for test_id in controls if after.get(test_id) != "passed"]
    failures = sorted(test_id for test_id, status in after.items() if status in ("error", "failure"))
    checks = [
        {"check": "candidate_source_matches", "passed": True},
        {"check": "target_fails_on_baseline", "passed": before.get(target) == "failure"},
        {"check": "target_passes_on_candidate", "passed": after.get(target) == "passed"},
        {"check": "baseline_controls_preserved", "passed": bool(controls) and not regressed,
         "baseline_passing": len(controls), "regressed_or_missing": regressed},
        {"check": "candidate_suite_has_no_failures", "passed": not failures, "failures": failures},
    ]
    passed = all(check["passed"] for check in checks)
    if repair["status"] == "verified" and not passed:
        raise ValueError("This candidate already has a verified archive. Start a separate review for new evidence.")

    verification = {
        "case_id": repair["case_id"],
        "status": "verified" if passed else "verification_failed",
        "candidate_sha256": tested_hash,
        "target_test": target,
        "baseline_junit_sha256": baseline_hash,
        "candidate_junit_sha256": candidate_hash,
        "checks": checks,
    }
    repair["status"] = verification["status"]
    library = make_experience_agent(workspace)
    archived = library.archive_project(ExperienceScope(**repair["scope"]), audit, repair, verification)
    write_report(run_path / "verification_report.json", verification)
    write_report(run_path / "repair_report.json", repair)
    return {**verification, "archived": archived, "path": str(run_path)}
