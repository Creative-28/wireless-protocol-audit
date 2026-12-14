"""Shared file and workspace operations for project runs."""

import json
import tempfile
from pathlib import Path

from .experience_agent import ExperienceAgent

DEFAULT_EXPERIENCE_LIMIT = 3


def make_experience_agent(workspace: Path) -> ExperienceAgent:
    workspace.mkdir(parents=True, exist_ok=True)
    return ExperienceAgent(workspace / "experience.sqlite3")


def write_report(path: Path, report: dict) -> None:
    """Replace a report atomically so a failed write leaves the previous version intact."""
    data = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    stream = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    temp = Path(stream.name)
    try:
        with stream:
            stream.write(data.encode("utf-8"))
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)
