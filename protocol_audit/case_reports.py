"""Compare existing project test reports for known case IDs without creating repair archives."""

import json
from collections import defaultdict
from pathlib import Path

from .conformance import protocol_name
from .project_verification import compare_junit, junit_results


def empty_mapping(profiles: dict) -> list[dict]:
    return [
        {"id": number, "protocol": name, "baseline_junit": None, "candidate_junit": None, "targets": []}
        for name, profile in profiles.items() for number in profile["cases"]
    ]


def _status(rows: list[dict], regression_ok: bool, has_candidate: bool) -> str:
    if any(row["baseline"] not in ("passed", "failure") for row in rows):
        return "incomplete"
    if has_candidate and any(row["candidate"] in ("skipped", "missing") for row in rows):
        return "incomplete"
    if any(row["baseline"] != "failure" for row in rows):
        return "not_reproduced"
    if not has_candidate:
        return "baseline_failed"
    if not regression_ok or not all(row["passed"] for row in rows):
        return "regression_failed"
    return "reports_passed"


def case_results(profiles: dict, mapping: Path | None, selected: dict | None = None) -> dict[int, dict]:
    """One test ID in a report pair can be credited to at most one case."""
    cases = {row["id"]: {"id": row["id"], "protocol": row["protocol"], "status": "not_covered"}
             for row in empty_mapping(profiles)}
    if mapping is None:
        return cases

    records = json.loads(mapping.read_text(encoding="utf-8-sig"))
    if not isinstance(records, list):
        raise ValueError("Expected a JSON list of case bindings.")
    seen = set()
    used = set()
    groups = defaultdict(dict)
    for row in records:
        if not isinstance(row, dict) or set(row) != {"id", "protocol", "baseline_junit", "candidate_junit", "targets"}:
            raise ValueError("Each row must contain id, protocol, baseline_junit, candidate_junit and targets.")
        key = row["id"]
        if type(key) is not int or key not in cases or key in seen:
            raise ValueError(f"Invalid or duplicate case ID: {key}")
        seen.add(key)
        if not isinstance(row["protocol"], str) or protocol_name(row["protocol"], profiles) != cases[key]["protocol"]:
            raise ValueError(f"Protocol mismatch for case {key}.")
        before, after, targets = row["baseline_junit"], row["candidate_junit"], row["targets"]
        if before is None and after is None and targets == []:
            continue
        if (not isinstance(before, str) or not before.strip()
                or (after is not None and (not isinstance(after, str) or not after.strip()))
                or not isinstance(targets, list) or not targets
                or any(not isinstance(name, str) or not name.strip() for name in targets)):
            raise ValueError(f"Provide a baseline and a nonempty list of test IDs for case {key}.")
        before = (mapping.parent / before).resolve()
        after = (mapping.parent / after).resolve() if after else None
        targets = [name.strip() for name in targets]
        if selected is not None and cases[key]["protocol"] not in selected:
            continue
        for name in targets:
            if (before, name) in used:
                raise ValueError(f"Repeated baseline target for case {key}: {name}")
            used.add((before, name))
        groups[before, after][key] = targets

    credited = set()
    for (before, after), bindings in groups.items():
        names = [name for tests in bindings.values() for name in tests]
        if after:
            comparison = compare_junit(before, after, names)
            targets_by_id = {row["test_id"]: row for row in comparison["target_results"]}
            # Target transitions are scored per case. Control checks cover the whole report pair.
            controls = [c["check"] for c in comparison["checks"]
                        if not c["check"].startswith("target_") and not c["passed"]]
            hashes = {k: comparison[k] for k in ("baseline_junit_sha256", "candidate_junit_sha256")}
        else:
            baseline, digest = junit_results(before)
            targets_by_id = {name: {"test_id": name, "baseline": baseline.get(name, "missing")} for name in names}
            controls = ["baseline_suite_has_no_errors"] if "error" in baseline.values() else []
            hashes = {"baseline_junit_sha256": digest}
        for key, ids in bindings.items():
            for name in ids:
                identity = (hashes["baseline_junit_sha256"], name)
                if identity in credited:
                    raise ValueError(f"Duplicate baseline evidence for case {key}: {name}")
                credited.add(identity)
            results = [targets_by_id[name] for name in ids]
            status = _status(results, not controls, after is not None)
            if controls and not after:
                status = "incomplete"
            cases[key].update(status=status, targets=results, failed_suite_checks=controls,
                              baseline_junit=str(before), candidate_junit=str(after) if after else None, **hashes)
    return cases
