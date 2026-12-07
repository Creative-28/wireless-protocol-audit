"""Independent control fixture with valid, non-default timer values."""

def lease_timers() -> tuple[int, int, int]:
    """Return T1, T2 and lease duration in seconds."""
    return (45, 70, 80)
