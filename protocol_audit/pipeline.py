"""Run the offline audit, repair, verification and archival steps in order."""

import hashlib
import json
import tempfile
from dataclasses import asdict
from difflib import unified_diff
from pathlib import Path

from . import detection_agent, repair_agent, verification
from .experience_agent import ExperienceAgent
from .index_agent import SourceIndex
from .model_agents import ModelAgents
from .model_client import ModelError
from .rules import RULE_ID

CASES = ("seed", "reuse", "retry", "normal")
CASES_DIR = Path(__file__).with_name("cases")
DEFAULT_EXPERIENCE_LIMIT = 3


def make_experience_agent(workspace: Path) -> ExperienceAgent:
    workspace.mkdir(parents=True, exist_ok=True)
    return ExperienceAgent(workspace / "experience.sqlite3")


def write_report(path: Path, report: dict) -> None:
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def run_case(
    sample: str,
    workspace: Path,
    use_experience: bool = True,
    update_library: bool = True,
    *,
    agents: ModelAgents | None = None,
    experience_limit: int = DEFAULT_EXPERIENCE_LIMIT,
) -> dict:
    if sample not in CASES:
        raise ValueError(f"Unknown teaching case: {sample}")

    outputs = workspace / "runs"
    outputs.mkdir(parents=True, exist_ok=True)
    run_dir = Path(tempfile.mkdtemp(prefix=f"{sample}-", dir=outputs))
    if agents is None:
        return process_case(sample, run_dir, workspace, use_experience, update_library, None, experience_limit)

    agents.start_case()
    try:
        result = process_case(sample, run_dir, workspace, use_experience, update_library, agents, experience_limit)
        return {**result, "model": agents.client.model, "model_calls": len(agents.trace)}
    except ModelError as error:
        raise ModelError(f"{error} Run directory: {run_dir}") from error
    finally:
        write_report(run_dir / "agent_trace.json", agents.report())


def process_case(
    sample: str, run_dir: Path, workspace: Path, use_experience: bool,
    update_library: bool, agents: ModelAgents | None, experience_limit: int,
) -> dict:
    source_file = f"protocol_audit/cases/{sample}.py"
    control_file = "protocol_audit/cases/normal.py"
    original = (CASES_DIR / f"{sample}.py").read_text(encoding="utf-8")
    control_source = (CASES_DIR / "normal.py").read_text(encoding="utf-8")
    source_hash = hashlib.sha256(original.encode("utf-8")).hexdigest()
    case_id = hashlib.sha256(f"{RULE_ID}:{source_file}:{source_hash}".encode("utf-8")).hexdigest()

    index = SourceIndex({source_file: original, control_file: control_source})
    index_summary = index.summary()
    write_report(run_dir / "code_index.json", index_summary)

    audit, location = detection_agent.audit(case_id, index, source_file)
    audit["sample"] = sample
    audit["source_sha256"] = source_hash
    if agents is not None and location is not None:
        selection = agents.choose_function(index_summary, source_file, location)
        assessment = agents.assess(original, selection)
        audit["model_assessment"] = {
            **assessment, "agrees_with_rule": assessment["status"] == audit["status"],
        }
    write_report(run_dir / "audit_report.json", audit)

    result = {"case": sample, "status": audit["status"], "path": str(run_dir)}
    if audit["status"] != "deviation":
        if location is not None:
            write_report(run_dir / "control_checks.json", verification.check_phases(location.values))
        return result

    library_file = workspace / "experience.sqlite3"
    library = None
    if update_library:
        library = make_experience_agent(workspace)
    elif use_experience and library_file.exists():
        library = ExperienceAgent(library_file, read_only=True)
    history = (
        library.search(case_id, limit=experience_limit, include_evidence=agents is not None)
        if library is not None and use_experience else []
    )
    control = index.timer_location(control_file).values

    attempts = []
    accepted_source = None
    options = repair_agent.propose(location.values, history)
    while options:
        if agents is None:
            proposal = options.pop(0)
            selection = {}
        else:
            chosen, reason = agents.select_repair(audit, options, history, attempts)
            proposal = options.pop(chosen)
            selection = {"model_reason": reason}
        candidate = location.replace_values(original, proposal.values)
        checks = verification.verify(source_file, original, location, candidate, control)
        passed = all(check["passed"] for check in checks)
        attempts.append({
            "strategy": proposal.strategy,
            "experience_id": proposal.experience_id,
            "candidate": asdict(proposal.values),
            "checks": checks,
            "passed": passed,
            **selection,
        })
        if passed:
            accepted_source = candidate
            break

    repair = {
        "case_id": case_id,
        "rule_id": RULE_ID,
        "sample": sample,
        "status": "verified" if accepted_source is not None else "unverified",
        "attempts": attempts,
        "matching_experiences": history,
    }
    if accepted_source is not None:
        diff = "".join(unified_diff(
            original.splitlines(keepends=True),
            accepted_source.splitlines(keepends=True),
            fromfile=f"a/{source_file}",
            tofile=f"b/{source_file}",
        ))
        repair["patch"] = diff
        (run_dir / "candidate.py").write_text(accepted_source, encoding="utf-8", newline="\n")
        (run_dir / "candidate.patch").write_text(diff, encoding="utf-8", newline="\n")
        if agents is not None:
            try:
                repair["experience_summary"] = agents.summarize_experience(audit, attempts[-1])
            except ModelError as error:
                repair["experience_summary_error"] = str(error)
    write_report(run_dir / "repair_report.json", repair)
    archived = library.record(sample, audit, repair) if library is not None and update_library else False
    return {
        **result,
        "status": repair["status"],
        "attempts": attempts,
        "archived": archived,
    }
