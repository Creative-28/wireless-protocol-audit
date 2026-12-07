"""Review source against a submitted RFC section and stage an evidence-backed candidate."""

import ast
import json
import tempfile
from dataclasses import asdict
from difflib import unified_diff
from pathlib import Path

from .experience_agent import ExperienceAgent, ExperienceScope
from .model_agents import ModelAgents
from .model_client import ModelError
from .pipeline import write_report
from .submission import RfcSection, SourceWindow, build_review_index, fingerprint, read_section, read_sources, resolve_review

KINDS = ["timers", "states", "field_handling", "response_behavior", "other"]
REVIEW_STATUS = ["potential_deviation", "no_deviation_in_excerpt", "insufficient_evidence"]
STRING = {"type": "string"}
MAX_PATCH_LINES = 12
SHORTLIST_SIZE = 8


def choice(values: list[str]) -> dict:
    return {"type": "string", "enum": values}


def prepare_submission(
    source_path: Path, rfc_path: Path, section: str, protocol: str, workspace: Path,
) -> tuple[Path, RfcSection, dict[str, str], list[SourceWindow]]:
    rfc = read_section(rfc_path, section)
    sources = read_sources(source_path)
    index, windows = build_review_index(sources, rfc, protocol)
    if not windows:
        raise ValueError("The submitted source does not contain any reviewable lines.")
    runs = workspace / "reviews"
    runs.mkdir(parents=True, exist_ok=True)
    run_path = Path(tempfile.mkdtemp(prefix=f"rfc{rfc.number}-", dir=runs))
    write_report(run_path / "source_index.json", index)
    write_report(run_path / "submission.json", {
        "protocol": protocol,
        "source_path": str(source_path.resolve()),
        "rfc_path": str(rfc_path.resolve()),
        "rfc": asdict(rfc),
        "source_files": len(sources),
        "indexed_windows": len(windows),
    })
    return run_path, rfc, sources, windows


def inspect_window(
    agents: ModelAgents, rfc: RfcSection, window: SourceWindow, source: str,
) -> dict:
    lines = source.splitlines()[window.start - 1:window.end]
    numbered = {str(i): line for i, line in enumerate(lines, start=window.start)}
    line_options = [""] + list(numbered)
    decision = agents.decide(
        "detection",
        "Review only the RFC requirement supplied and the code excerpt. "
        "Report a potential deviation only with an exact RFC quote and relevant code line range. "
        "Use insufficient_evidence when definitions or runtime context are missing. "
        "Use empty evidence fields if a finding cannot be grounded. Do not suggest triggering inputs.",
        {"rfc": rfc.model_context(), "file": window.file, "lines": numbered},
        "assess_source",
        {"status": choice(REVIEW_STATUS), "problem_type": choice(KINDS), "reason": STRING,
         "rfc_quote": STRING, "first_line": choice(line_options), "last_line": choice(line_options)},
    )

    if decision["status"] == "potential_deviation":
        quote = " ".join(decision["rfc_quote"].split())
        first = int(decision["first_line"] or 0)
        last = int(decision["last_line"] or 0)
        if not quote or quote not in " ".join(rfc.text.split()) or not window.start <= first <= last <= window.end:
            decision["status"] = "insufficient_evidence"
            decision["evidence_error"] = "The submission does not substantiate the model's citation."
    return {"file": window.file, "window": window.summary(), **decision}


def draft_repair(
    workspace: Path, run_path: Path, protocol: str, rfc: RfcSection,
    finding: dict, source: str, audit: dict, agents: ModelAgents, top_k: int,
    *, previous_attempt: dict | None = None,
) -> dict:
    file = finding["file"]
    first, last = int(finding["first_line"]), int(finding["last_line"])
    scope = ExperienceScope(protocol, rfc.rule_id, finding["problem_type"], fingerprint(rfc.text))
    case_id = fingerprint(f"{scope}:{file}:{fingerprint(source)}")
    audit["case_id"] = case_id
    library_path = workspace / "experience.sqlite3"
    shortlist = []
    if library_path.is_file():
        shortlist = ExperienceAgent(library_path, read_only=True).search(
            case_id, limit=top_k, scope=scope, include_evidence=True,
        )
    result = {
        "case_id": case_id,
        "scope": asdict(scope),
        "file": file,
        "line_start": first,
        "line_end": last,
        "status": "needs_review",
        "source_sha256": fingerprint(source),
        "matching_experiences": shortlist,
        "retrieval_limit": top_k,
    }

    if last - first + 1 > MAX_PATCH_LINES:
        result["reason"] = "The cited range needs a smaller, reviewed change."
        return result

    lines = source.splitlines(keepends=True)
    original_block = "".join(lines[first - 1:last])
    context = {
        "rfc": rfc.model_context(), "finding": finding, "block": original_block,
        "nearby": "".join(lines[max(0, first - 5):first - 1] + lines[last:last + 4]),
        "shortlist": shortlist,
    }
    if previous_attempt is not None:
        context["previous_attempt"] = previous_attempt
    suggestion = agents.decide(
        "repair",
        "Propose a local source correction for the cited RFC requirement. "
        "Return replacement code for exactly the provided block, with its indentation. "
        "Return decision needs_review if the change requires additional context. "
        "Select an experience ID only when its lesson was applied.",
        context,
        "propose_correction",
        {"decision": choice(["candidate", "needs_review"]), "replacement": STRING, "reason": STRING,
         "experience_id": choice([""] + [item["case_id"] for item in shortlist])},
    )
    result["reason"] = suggestion["reason"]
    if suggestion["decision"] == "needs_review":
        return result

    replacement = suggestion["replacement"].replace("\r\n", "\n").replace("\r", "\n").rstrip("\n")
    if original_block.endswith(("\n", "\r")):
        replacement += "\n"
    if "\r\n" in original_block:
        replacement = replacement.replace("\n", "\r\n")
    if replacement == original_block:
        result["reason"] = "The proposed replacement is identical to the original."
        return result

    candidate = "".join(lines[:first - 1]) + replacement + "".join(lines[last:])
    if previous_attempt is not None and fingerprint(candidate) == previous_attempt["candidate_sha256"]:
        result["reason"] = "The proposal repeats the candidate that failed regression."
        return result
    if Path(file).suffix.lower() == ".py":
        try:
            ast.parse(candidate)
        except SyntaxError as error:
            result["reason"] = f"The candidate was rejected by the Python parser: {error.msg}"
            return result

    candidate_path = run_path / "candidate" / file
    candidate_path.parent.mkdir(parents=True, exist_ok=True)
    candidate_path.write_bytes(candidate.encode("utf-8"))

    diff = unified_diff(lines, candidate.splitlines(keepends=True), f"a/{file}", f"b/{file}")
    patch = "".join(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n" for line in diff)
    (run_path / "candidate.patch").write_bytes(patch.encode("utf-8"))
    result.update({
        "status": "pending_verification", "candidate_path": candidate_path.relative_to(run_path).as_posix(),
        "candidate_sha256": fingerprint(candidate), "experience_id": suggestion["experience_id"] or None,
    })
    try:
        result["experience_summary"] = agents.decide(
            "experience", "Draft a short proposed lesson, conditional on the regression tests passing.",
            {"rule_id": rfc.rule_id, "problem_type": finding["problem_type"], "observed_issue": finding["reason"],
             "candidate_reason": suggestion["reason"]},
            "draft_experience_note", {"lesson": STRING},
        )
    except ModelError as error:
        result["experience_summary_error"] = str(error)
    return result


def review_submission(
    workspace: Path, source: Path, rfc_file: Path, section: str, protocol: str,
    agents: ModelAgents, *, window_limit: int = 3, top_k: int = 3,
) -> dict:
    run_path, rfc, sources, pending = prepare_submission(source, rfc_file, section, protocol, workspace)
    findings = []
    total = len(pending)
    agents.start_case()
    try:
        for _ in range(min(total, window_limit)):
            options = pending[:SHORTLIST_SIZE]
            selected = agents.decide(
                "index", "Choose the most relevant unreviewed source window for the supplied RFC section.",
                {"rule": rfc.rule_id, "heading": rfc.heading, "options": [row.summary() for row in options]},
                "select_review_window",
                {"id": choice([row.id for row in options]), "reason": STRING},
            )
            window = next(row for row in options if row.id == selected["id"])
            pending.remove(window)
            findings.append(inspect_window(agents, rfc, window, sources[window.file]))

        audit = {
            "protocol": protocol,
            "rule_id": rfc.rule_id,
            "rfc_heading": rfc.heading,
            "rfc_source_line": rfc.line,
            "rfc_section_sha256": fingerprint(rfc.text),
            "coverage": {"indexed_windows": total, "reviewed_windows": len(findings)},
            "findings": findings,
        }
        write_report(run_path / "audit_report.json", audit)
        selected = next((row for row in findings if row["status"] == "potential_deviation"), None)
        repair_status = "no_candidate"
        if selected:
            repair = draft_repair(workspace, run_path, protocol, rfc, selected,
                                  sources[selected["file"]], audit, agents, top_k)
            write_report(run_path / "audit_report.json", audit)
            write_report(run_path / "repair_report.json", repair)
            repair_status = repair["status"]
        return {
            "path": str(run_path), "coverage": audit["coverage"], "model": agents.client.model,
            "potential_deviations": sum(row["status"] == "potential_deviation" for row in findings),
            "repair_status": repair_status,
        }
    except ModelError as error:
        raise ModelError(f"{error} Review directory: {run_path}") from error
    finally:
        write_report(run_path / "agent_trace.json", agents.report())


def revise_review(workspace: Path, prior: Path, agents: ModelAgents, top_k: int = 3) -> dict:
    prior = resolve_review(workspace, prior)
    submission = json.loads((prior / "submission.json").read_bytes())
    audit = json.loads((prior / "audit_report.json").read_bytes())
    rejected = json.loads((prior / "repair_report.json").read_bytes())
    evidence = json.loads((prior / "verification_report.json").read_bytes())
    if (rejected["status"] != "verification_failed" or evidence["status"] != "verification_failed"
            or evidence["case_id"] != rejected["case_id"]
            or evidence["candidate_sha256"] != rejected["candidate_sha256"]):
        raise ValueError("A retry requires a candidate with failed regression evidence.")

    selected = next(row for row in audit["findings"] if row["status"] == "potential_deviation")
    source_root = Path(submission["source_path"])
    source_path = (source_root / selected["file"]).resolve() if source_root.is_dir() else source_root
    if source_root.is_dir() and not source_path.is_relative_to(source_root):
        raise ValueError("The original file is outside the submitted source directory.")
    source = source_path.read_bytes().decode("utf-8")
    if fingerprint(source) != rejected["source_sha256"]:
        raise ValueError("The original source changed. Submit a new review.")

    rfc = RfcSection(**submission["rfc"])
    run_path = Path(tempfile.mkdtemp(prefix=f"rfc{rfc.number}-", dir=prior.parent))
    write_report(run_path / "submission.json", {**submission, "previous_review": str(prior)})
    for name in ("source_index.json", "audit_report.json"):
        (run_path / name).write_bytes((prior / name).read_bytes())
    failed_attempt = {
        "candidate_sha256": rejected["candidate_sha256"],
        "reason": rejected["reason"],
        "patch": (prior / "candidate.patch").read_text(encoding="utf-8"),
        "failed_checks": [row for row in evidence["checks"] if not row["passed"]],
    }
    agents.start_case()
    try:
        repair = draft_repair(workspace, run_path, submission["protocol"], rfc,
                              selected, source, audit, agents, top_k, previous_attempt=failed_attempt)
        write_report(run_path / "repair_report.json", repair)
        return {"path": str(run_path), "previous_review": str(prior), "repair_status": repair["status"]}
    except ModelError as error:
        raise ModelError(f"{error} Review directory: {run_path}") from error
    finally:
        write_report(run_path / "agent_trace.json", agents.report())
