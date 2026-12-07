"""Early example used to create the first verified experience."""

def lease_timers() -> tuple[int, int, int]:
    """Return T1, T2 and lease duration in seconds."""
    return (70, 60, 100)


def lease_label() -> str:
    """Describe the unit presented in the teaching demo."""
    return "seconds"


def describe_lease() -> str:
    """Format the teaching schedule for display."""
    return f"{lease_timers()} {lease_label()}"
