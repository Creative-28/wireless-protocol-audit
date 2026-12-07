"""Check candidate timing and the surrounding source without importing a fixture."""

from .index_agent import SourceIndex, TimerLocation
from .rules import LeaseTimers


def check_phases(timers: LeaseTimers) -> dict:
    t1, t2, expiry = timers.t1, timers.t2, timers.duration
    boundaries = (
        (0, "BOUND"), (t1 - 1, "BOUND"), (t1, "RENEWING"),
        (t2 - 1, "RENEWING"), (t2, "REBINDING"),
        (expiry - 1, "REBINDING"), (expiry, "EXPIRED"),
    )
    observations = [
        {"elapsed": time, "expected": expected, "observed": timers.phase_at(time)}
        for time, expected in boundaries
    ]
    return {
        "check": "lease_phase_boundaries",
        "passed": all(row["expected"] == row["observed"] for row in observations),
        "observations": observations,
    }


def verify(
    file: str,
    original: str,
    location: TimerLocation,
    candidate: str,
    control: LeaseTimers,
) -> list[dict]:
    control_result = check_phases(control)
    control_result["check"] = "known_good_control"
    try:
        updated = SourceIndex({file: candidate}).timer_location(file)
    except (SyntaxError, ValueError) as error:
        return [control_result, {"check": "parse_candidate", "passed": False, "reason": str(error)}]

    before, after = original.encode("utf-8"), candidate.encode("utf-8")
    unchanged = (before[:location.start_byte] == after[:updated.start_byte]
                 and before[location.end_byte:] == after[updated.end_byte:])
    return [
        {"check": "source_outside_timer_tuple_preserved", "passed": unchanged},
        {"check": "lease_duration_preserved", "passed": updated.values.duration == location.values.duration},
        {"check": "rfc_timer_order", "passed": updated.values.conforms()},
        check_phases(updated.values),
        control_result,
    ]
