"""Check the selected requirement and produce auditable source evidence."""

from dataclasses import asdict

from .index_agent import SourceIndex, TimerLocation
from .rules import PROBLEM_TYPE, PROTOCOL, REQUIREMENT, RULE_ID, SECTION, SOURCE_URL


def audit(case_id: str, index: SourceIndex, file: str) -> tuple[dict, TimerLocation | None]:
    report = {
        "case_id": case_id,
        "protocol": PROTOCOL,
        "rule_id": RULE_ID,
        "problem_type": PROBLEM_TYPE,
        "section": SECTION,
        "requirement": REQUIREMENT,
        "rfc_url": SOURCE_URL,
        "location": {"file": file, "function": "lease_timers"},
    }
    try:
        location = index.timer_location(file)
    except ValueError as error:
        return {**report, "status": "unsupported", "reason": str(error)}, None

    values = location.values
    report["location"]["line"] = location.line
    report["observed"] = asdict(values)
    report["status"] = "conforming" if values.conforms() else "deviation"
    report["reason"] = (
        f"Observed T1={values.t1}, T2={values.t2}, lease duration={values.duration}. "
        + ("The timer order conforms." if values.conforms() else "The required order is violated.")
    )
    return report, location
