"""Index Python functions and choose among the submitted source windows."""

import ast
from typing import TYPE_CHECKING

from .model_agents import ModelAgents, STRING, choice

if TYPE_CHECKING:
    from .submission import RfcSection, SourceWindow

SHORTLIST_SIZE = 8


def python_functions(file: str, source: str) -> list[dict]:
    tree = ast.parse(source.removeprefix("\ufeff"), filename=file)
    return [
        {
            "name": node.name,
            "start_line": node.lineno,
            "end_line": node.end_lineno,
            "summary": ast.get_docstring(node) or "",
            "calls": sorted({ast.unparse(call.func) for call in ast.walk(node) if isinstance(call, ast.Call)}),
        }
        for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    ]


def select_window(agents: ModelAgents, rfc: "RfcSection", pending: list["SourceWindow"]) -> "SourceWindow":
    options = pending[:SHORTLIST_SIZE]
    selected = agents.decide(
        "index", "Choose the most relevant unreviewed source window for the supplied RFC section.",
        {"rule": rfc.rule_id, "heading": rfc.heading, "options": [row.summary() for row in options]},
        "select_review_window",
        {"id": choice([row.id for row in options]), "reason": STRING},
    )
    return next(row for row in options if row.id == selected["id"])
