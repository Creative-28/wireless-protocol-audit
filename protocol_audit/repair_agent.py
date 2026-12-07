"""Propose bounded, local repairs for the supported teaching rule."""

from dataclasses import dataclass

from .rules import LeaseTimers

PRESERVE_T2 = "keep-existing-t2"
DEFAULT_TIMERS = "use-rfc-default-proportions"
STRATEGIES = (PRESERVE_T2, DEFAULT_TIMERS)


@dataclass(frozen=True)
class Proposal:
    strategy: str
    values: LeaseTimers
    experience_id: str | None = None


def propose(current: LeaseTimers, history: list[dict]) -> list[Proposal]:
    """Reuse a known repair recipe with the current lease length."""
    length = current.duration
    renewal = length // 2
    rebinding = 7 * length // 8
    choices = {
        PRESERVE_T2: LeaseTimers(renewal, current.t2, length),
        DEFAULT_TIMERS: LeaseTimers(renewal, rebinding, length),
    }
    proposals = []
    seen = set()
    recipes = [(case["strategy"], case["case_id"]) for case in history]
    rules = [(name, None) for name in STRATEGIES if choices[name].conforms()]
    for strategy, experience_id in recipes + rules:
        if strategy in choices and choices[strategy] not in seen:
            proposals.append(Proposal(strategy, choices[strategy], experience_id))
            seen.add(choices[strategy])
    return proposals
