"""The RFC requirement and the data model used by the teaching scheduler."""

from dataclasses import dataclass

PROTOCOL = "DHCPv4"
SECTION = "RFC 2131 §4.4.5"
RULE_ID = "rfc2131-4.4.5-timer-order"
SOURCE_URL = "https://www.rfc-editor.org/rfc/rfc2131.html#section-4.4.5"
REQUIREMENT = "T1 < T2 < lease duration"
PROBLEM_TYPE = "lease_timer_order"
MODEL_VERSION = "literal-timers-v1"


@dataclass(frozen=True)
class LeaseTimers:
    """Positive integer times relative to the start of a teaching lease."""

    t1: int
    t2: int
    duration: int

    def conforms(self) -> bool:
        return 0 < self.t1 < self.t2 < self.duration

    def phase_at(self, elapsed: int) -> str:
        if elapsed >= self.duration:
            return "EXPIRED"
        if elapsed >= self.t2:
            return "REBINDING"
        if elapsed >= self.t1:
            return "RENEWING"
        return "BOUND"
