"""Persist the two reports together and rank reusable repair experience."""

import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from .repair_agent import STRATEGIES
from .rules import MODEL_VERSION, PROBLEM_TYPE, PROTOCOL, RULE_ID

SCHEMA = """
CREATE TABLE IF NOT EXISTS experiences (
    case_id TEXT PRIMARY KEY,
    sample TEXT NOT NULL,
    protocol TEXT NOT NULL,
    rule_id TEXT NOT NULL,
    problem_type TEXT NOT NULL,
    model_version TEXT NOT NULL,
    strategy TEXT NOT NULL,
    audit_report TEXT NOT NULL,
    repair_report TEXT NOT NULL,
    saved_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS experience_rule
    ON experiences(protocol, rule_id, problem_type, model_version);
CREATE TABLE IF NOT EXISTS feedback (
    experience_id TEXT NOT NULL REFERENCES experiences(case_id),
    current_case_id TEXT NOT NULL,
    passed INTEGER NOT NULL CHECK (passed IN (0, 1)),
    PRIMARY KEY (experience_id, current_case_id)
);
"""

RANKED_CASES = """
SELECT e.case_id, e.sample, e.protocol, e.rule_id, e.problem_type, e.strategy, e.saved_at,
       COUNT(f.experience_id) AS prior_uses,
       COALESCE(SUM(f.passed), 0) AS successful_uses,
       (1.0 + COALESCE(SUM(f.passed), 0)) / (2 + COUNT(f.experience_id)) AS score
       {evidence}
  FROM experiences e
  LEFT JOIN feedback f ON f.experience_id = e.case_id
 WHERE e.case_id <> ? {scope}
 GROUP BY e.case_id
 ORDER BY score DESC, e.saved_at DESC, e.case_id
"""


@dataclass(frozen=True)
class ExperienceScope:
    protocol: str
    rule_id: str
    problem_type: str
    model_version: str


TEACHING_SCOPE = ExperienceScope(PROTOCOL, RULE_ID, PROBLEM_TYPE, MODEL_VERSION)


class ExperienceAgent:
    def __init__(self, path: Path, *, read_only: bool = False):
        self.path = path
        self.read_only = read_only
        if not read_only:
            with closing(self.connect()) as connection:
                connection.executescript(SCHEMA)

    def connect(self) -> sqlite3.Connection:
        if self.read_only:
            connection = sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True, timeout=15)
        else:
            connection = sqlite3.connect(self.path, timeout=15)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def count(self) -> int:
        with closing(self.connect()) as connection:
            return connection.execute("SELECT COUNT(*) FROM experiences").fetchone()[0]

    def search(
        self, current_case_id: str = "", *,
        limit: int | None = None, include_evidence: bool = False,
        scope: ExperienceScope | None = TEACHING_SCOPE,
    ) -> list[dict]:
        if limit is not None and limit < 1:
            raise ValueError("The experience limit must be positive.")
        scope_sql = "AND e.protocol = ? AND e.rule_id = ? AND e.problem_type = ? AND e.model_version = ?"
        sql = RANKED_CASES.format(evidence=", e.repair_report" if include_evidence else "",
                                scope=scope_sql if scope is not None else "")
        args = (current_case_id,)
        if scope is not None:
            args += (scope.protocol, scope.rule_id, scope.problem_type, scope.model_version)
        if limit is not None:
            sql += " LIMIT ?"
            args += (limit,)
        with closing(self.connect()) as connection:
            results = [dict(row) for row in connection.execute(sql, args)]
        if include_evidence:
            for row in results:
                report = json.loads(row.pop("repair_report"))
                if "attempts" in report:
                    winner = next(attempt for attempt in report["attempts"] if attempt["passed"])
                    row["verified_timers"] = winner["candidate"]
                    row["passed_checks"] = [check["check"] for check in winner["checks"]]
                else:
                    row["passed_checks"] = [check["check"] for check in report["verification"]["checks"]]
                lesson = report.get("experience_summary", {}).get("lesson")
                if lesson:
                    row["lesson"] = lesson[:240]
        return results

    def archive_project(
        self, scope: ExperienceScope, audit: dict, repair: dict, verification: dict,
    ) -> bool:
        case_id = repair["case_id"]
        if case_id != audit.get("case_id") or case_id != verification.get("case_id"):
            raise ValueError("The audit, candidate and test evidence belong to different cases.")
        passed = bool(verification["checks"]) and all(row["passed"] for row in verification["checks"])
        with closing(self.connect()) as connection, connection:
            used = repair.get("experience_id")
            if used and used != case_id:
                connection.execute(
                    """INSERT INTO feedback VALUES (?, ?, ?)
                       ON CONFLICT(experience_id, current_case_id) DO UPDATE SET passed=excluded.passed""",
                    (used, case_id, int(passed)),
                )
            if not passed:
                return False
            cursor = connection.execute(
                """INSERT INTO experiences
                    (case_id, sample, protocol, rule_id, problem_type, model_version,
                     strategy, audit_report, repair_report)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(case_id) DO NOTHING""",
                (case_id, repair["file"], scope.protocol, scope.rule_id, scope.problem_type,
                 scope.model_version, "source-correction",
                 json.dumps(audit, ensure_ascii=False),
                 json.dumps({**repair, "verification": verification}, ensure_ascii=False)),
            )
            return cursor.rowcount == 1

    def record(self, sample: str, audit: dict, repair: dict) -> bool:
        case_id = audit["case_id"]
        if case_id != repair["case_id"] or audit["status"] != "deviation":
            raise ValueError("The audit and repair reports do not describe the same deviation.")

        attempts = repair["attempts"]
        winner = next((row for row in attempts if row["passed"]), None)
        if repair["status"] not in ("verified", "unverified"):
            raise ValueError("Unknown repair status.")
        if (repair["status"] == "verified") != (winner is not None):
            raise ValueError("Repair status does not match verification evidence.")

        feedback = [(row["experience_id"], case_id, int(row["passed"]))
                    for row in attempts if row["experience_id"] and row["experience_id"] != case_id]
        with closing(self.connect()) as connection, connection:
            connection.executemany(
                "INSERT OR IGNORE INTO feedback VALUES (?, ?, ?)",
                feedback,
            )
            if winner is None:
                return False
            if winner["strategy"] not in STRATEGIES or not winner["checks"]:
                raise ValueError("Missing supported repair strategy or regression evidence.")
            if not all(check["passed"] for check in winner["checks"]):
                raise ValueError("Only repairs that pass all checks can be archived.")
            cursor = connection.execute(
                """INSERT INTO experiences
                    (case_id, sample, protocol, rule_id, problem_type, model_version,
                     strategy, audit_report, repair_report)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(case_id) DO NOTHING""",
                (case_id, sample, PROTOCOL, RULE_ID, PROBLEM_TYPE, MODEL_VERSION,
                 winner["strategy"], json.dumps(audit, ensure_ascii=False),
                 json.dumps(repair, ensure_ascii=False)),
            )
            return cursor.rowcount == 1
