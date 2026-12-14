"""Persist the two reports together and rank reusable repair experience."""

import json
import sqlite3
from contextlib import closing
from dataclasses import astuple, dataclass
from pathlib import Path

# 沿用已有 SQLite 表结构，只读取由源码修复流程归档的记录。
PROJECT_STRATEGY = "source-correction"
SCOPE_MATCH = "e.protocol = ? AND e.rule_id = ? AND e.problem_type = ? AND e.model_version = ?"

# experiences 用案例 ID 去重并成对保存审计、修复报告。
# feedback 按历史经验和使用它的案例记录回归结果，用于后续检索排序。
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

# 评分为 (成功次数 + 1) / (使用次数 + 2)，从未复用的记录初始为 0.5。
# 同分时优先返回较新的记录，再用案例 ID 保持顺序稳定。
RANKED_CASES = """
SELECT e.case_id, e.sample, e.protocol, e.rule_id, e.problem_type, e.strategy, e.saved_at,
       COUNT(f.experience_id) AS prior_uses,
       COALESCE(SUM(f.passed), 0) AS successful_uses,
       (1.0 + COALESCE(SUM(f.passed), 0)) / (2 + COUNT(f.experience_id)) AS score
       {evidence}
  FROM experiences e
  LEFT JOIN feedback f ON f.experience_id = e.case_id
 WHERE e.strategy = ? AND e.case_id <> ? {scope}
 GROUP BY e.case_id
 ORDER BY score DESC, e.saved_at DESC, e.case_id
"""


@dataclass(frozen=True)
class ExperienceScope:
    # 沿用旧表的 model_version 字段保存 RFC 小节正文指纹。
    protocol: str
    rule_id: str
    problem_type: str
    model_version: str


class ExperienceAgent:
    def __init__(self, path: Path, *, read_only: bool = False):
        self.path = path
        self.read_only = read_only
        # 只有写入模式才创建表和索引，查询模式直接打开现有数据库。
        if not read_only:
            with closing(self.connect()) as connection:
                connection.executescript(SCHEMA)

    def connect(self) -> sqlite3.Connection:
        if self.read_only:
            connection = sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True, timeout=15)
        else:
            connection = sqlite3.connect(self.path, timeout=15)
        # 按字段名读取 SQL 结果，并在每个连接上启用外键检查。
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def count(self) -> int:
        with closing(self.connect()) as connection:
            return connection.execute(
                "SELECT COUNT(*) FROM experiences WHERE strategy = ?", (PROJECT_STRATEGY,)
            ).fetchone()[0]

    def search(
        self, current_case_id: str = "", *,
        limit: int | None = None, include_evidence: bool = False,
        scope: ExperienceScope | None = None,
    ) -> list[dict]:
        if limit is not None and limit < 1:
            raise ValueError("The experience limit must be positive.")
        # 检索先排除当前案例，再按适用范围筛选。指定 limit 时，SQLite 只返回前几条。
        sql = RANKED_CASES.format(evidence=", e.repair_report" if include_evidence else "",
                                  scope="AND " + SCOPE_MATCH if scope is not None else "")
        args = (PROJECT_STRATEGY, current_case_id)
        if scope is not None:
            args += astuple(scope)
        if limit is not None:
            sql += " LIMIT ?"
            args += (limit,)
        with closing(self.connect()) as connection:
            results = [dict(row) for row in connection.execute(sql, args)]
        # 调用方请求证据时，从对应报告提取检查项和最多 240 字符的经验说明。
        if include_evidence:
            for row in results:
                report = json.loads(row.pop("repair_report"))
                row["passed_checks"] = [check["check"] for check in report["verification"]["checks"]]
                lesson = report.get("experience_summary", {}).get("lesson")
                if lesson:
                    row["lesson"] = lesson[:240]
        return results

    def archive_project(
        self, scope: ExperienceScope, audit: dict, repair: dict, verification: dict,
    ) -> bool:
        # 正式审计入库前，确认审计、修复与测试证据三份报告使用同一个案例 ID。
        case_id = repair["case_id"]
        if case_id != audit.get("case_id") or case_id != verification.get("case_id"):
            raise ValueError("The audit, candidate and test evidence belong to different cases.")
        if repair.get("candidate_sha256") != verification.get("candidate_sha256"):
            raise ValueError("The candidate and test evidence refer to different revisions.")
        passed = bool(verification["checks"]) and all(row["passed"] is True for row in verification["checks"])
        status = "verified" if passed else "verification_failed"
        if repair.get("status", status) != status or verification.get("status", status) != status:
            raise ValueError("Repair status does not match verification evidence.")
        with closing(self.connect()) as connection, connection:
            # 无论本次回归是否通过，都记录已复用经验的效果。同一对案例只保留一条反馈。
            used = repair.get("experience_id")
            if used and used != case_id:
                if not connection.execute(
                    f"SELECT 1 FROM experiences e WHERE e.case_id = ? AND e.strategy = ? AND {SCOPE_MATCH}",
                    (used, PROJECT_STRATEGY, *astuple(scope)),
                ).fetchone():
                    raise ValueError("The selected experience does not belong to this repair scope.")
                connection.execute(
                    """INSERT INTO feedback VALUES (?, ?, ?)
                       ON CONFLICT(experience_id, current_case_id) DO UPDATE SET passed=excluded.passed""",
                    (used, case_id, int(passed)),
                )
            if not passed:
                return False
            # 只有全部检查通过才归档，并将验证报告合并进修复报告。同案例重复归档时跳过。
            cursor = connection.execute(
                """INSERT INTO experiences
                    (case_id, sample, protocol, rule_id, problem_type, model_version,
                     strategy, audit_report, repair_report)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(case_id) DO NOTHING""",
                (case_id, repair["file"], *astuple(scope), PROJECT_STRATEGY,
                 json.dumps(audit, ensure_ascii=False),
                 json.dumps({**repair, "verification": verification}, ensure_ascii=False)),
            )
            return cursor.rowcount == 1
