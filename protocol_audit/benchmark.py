"""Run independent conformance checks and report known-case evidence coverage."""

import json
import tempfile
from collections import Counter
from pathlib import Path

from .case_reports import case_results, empty_mapping
from .conformance import SAMPLES, catalog, check_headers, checked_bytes, load_headers, protocol_name
from .lwip_test import SUITES, run_lwip_tests
from .pipeline import write_report
from .project_verification import junit_results

LABELS = {
    "not_covered": "未关联测试", "incomplete": "证据不完整", "not_reproduced": "原版未全部复现",
    "baseline_failed": "原版目标失败，待测候选", "regression_failed": "回归未通过",
    "reports_passed": "两份报告符合验收条件",
}


def _markdown(report: dict) -> str:
    totals = report["totals"]
    lines = [
        "# 六协议回归评测" if len(report["protocols"]) == 6 else "# 协议回归评测", "",
        f"本次纳入 {totals['cases']} 条已登记案例，其中 {totals['paired_cases']} 条有前后两份报告，"
        f"{totals['reports_passed']} 条通过报告比对。源码常量与正常行为检查单独计数。", "",
        "| 协议 | 规范 | 实现 | 常量通过 / 总数 | 本机运行 | 外部测试通过 / 总数 | 案例数 | 双报告通过 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for name, row in report["protocols"].items():
        run = row["runtime"]
        display = {"not_requested": "未运行", "no_adapter": "未接入", "error": "执行出错"}.get(run["status"])
        if not display:
            display = f"[{run['passed']} / {run['tests']}]({run['report']})"
        suite = row.get("external")
        external = f"{suite['passed']} / {suite['tests']}" if suite else "未提交"
        lines.append(f"| {name} | RFC {row['rfc']} | {row['archive']} | {row['passed']} / {len(row['rules'])} "
                     f"| {display} | {external} | {len(row['cases'])} | {row['counts'].get('reports_passed', 0)} |")
    for name, row in report["protocols"].items():
        if row["runtime"]["status"] == "error":
            lines.extend(["", f"{name} 执行错误    {row['runtime']['error']}"])
    lines += [
        "", "常量检查只核对头文件中的数值声明。运行检查仅涵盖已列出的正常场景。"
        "外部 JUnit 的用例映射由测试方提供，报告比对不会写入修复经验库。", "",
        "## 版本记录", "",
    ]
    for project, spec in report["implementations"].items():
        lines.append(f"- {project} `{spec.get('commit', spec.get('checkout'))}`")
    lines += ["", "## 规范与源码对照", "", "| 协议 | RFC 小节 | 源码位置 | 常量 | 预期 | 实际 | 结论 |",
              "| --- | --- | --- | --- | --- | --- | --- |"]
    for name, row in report["protocols"].items():
        for rule in row["rules"]:
            result = {"passed": "一致", "failed": "不一致", "unresolved": "无法判定"}[rule["status"]]
            value = rule["actual"] if rule["actual"] is not None else "—"
            lines.append(f"| {name} | {rule['section']} | `{rule['file']}:{rule['line'] or '—'}` "
                         f"| `{rule['symbol']}` | {rule['expected']} | {value} | {result} |")
    lines += ["", "## 公开案例的回归证据", "", "| 协议 | 案例编号 | 证据状态 |", "| --- | --- | --- |"]
    for name, row in report["protocols"].items():
        for state in LABELS:
            numbers = [str(item["id"]) for item in row["cases"] if item["status"] == state]
            if numbers:
                lines.append(f"| {name} | {', '.join(numbers)} | {LABELS[state]} |")
    lines += ["", "每项的 RFC 原文、文件指纹及测试状态见 [详细结果](report.json)。", ""]
    return "\n".join(lines)


def _external_suites(selected: dict, sources: list[str]) -> dict:
    suites = {}
    for entry in sources:
        protocol, sep, filename = entry.partition("=")
        if not sep or not filename:
            raise ValueError("Use --suite PROTOCOL=path/to/junit.xml.")
        name = protocol_name(protocol, selected)
        if name in suites:
            raise ValueError(f"Repeated suite for {name}.")
        tests, digest = junit_results(Path(filename))
        if any(s["sha256"] == digest for s in suites.values()):
            raise ValueError("The same JUnit suite cannot be credited to multiple protocols.")
        counts = Counter(tests.values())
        suites[name] = {
            "path": str(Path(filename).resolve()), "sha256": digest, "tests": len(tests),
            "passed": counts["passed"], "skipped": counts["skipped"],
            "failures": [key for key, status in tests.items() if status in ("failure", "error")],
        }
    return suites


def _native_suite(name: str, out: Path, archive: Path) -> dict:
    try:
        build = run_lwip_tests(out, protocol=name, archive=archive)
    except (ValueError, OSError) as error:
        return {"status": "error", "error": str(error)}
    baseline = build["baseline"]
    return {
        "status": build["status"], "tests": baseline["tests"],
        "passed": baseline["tests"] - len(baseline["failures"]),
        "report": (Path(build["path"]).relative_to(out) / "build_report.json").as_posix(),
    }


def benchmark(
    workspace: Path, *, protocol: str | None = None, samples: Path = SAMPLES,
    checkout: Path | None = None, evidence: Path | None = None, runtime: bool = False,
    require_coverage: bool = False, suites: list[str] | None = None,
) -> dict:
    """Measure the selected scope without turning a green control into a verified repair."""
    data = catalog()
    all_profiles = data["protocols"]
    selected = all_profiles
    if protocol is not None:
        name = protocol_name(protocol, all_profiles)
        selected = {name: all_profiles[name]}
    if checkout is not None and (not protocol or runtime):
        raise ValueError("--checkout requires one --protocol and cannot run native tests.")
    headers = load_headers(samples, data, selected, checkout)
    cases = case_results(all_profiles, evidence, selected)
    external = _external_suites(selected, suites or [])
    parent = workspace / "benchmarks"
    parent.mkdir(parents=True, exist_ok=True)
    out = Path(tempfile.mkdtemp(prefix="run-", dir=parent))
    report = {"protocols": {}, "implementations": {}, "case_list_sha256": data["case_list_sha256"]}
    pdf = samples / "01-论文与公开附件" / "BugList.pdf"
    report["case_list_checked"] = pdf.is_file()
    if pdf.is_file():
        checked_bytes(pdf, data["case_list_sha256"])

    for name, profile in selected.items():
        project = profile["archive"]
        archive = data["archives"][project]
        report["implementations"][project] = {"checkout": str(checkout.resolve())} if checkout else archive
        rules = check_headers(samples, profile, headers)
        records = [cases[number] for number in profile["cases"]]
        execution = {"status": "not_requested" if name in SUITES else "no_adapter"}
        if runtime and name in SUITES:
            execution = _native_suite(name, out, samples / "03-开源实现参考" / archive["file"])
        report["protocols"][name] = {
            "rfc": profile["rfc"], "rfc_sha256": profile["rfc_sha256"], "archive": project,
            "rules": rules, "passed": sum(rule["status"] == "passed" for rule in rules),
            "runtime": execution, "external": external.get(name), "cases": records,
            "counts": dict(Counter(c["status"] for c in records)),
        }
    rows = list(report["protocols"].values())
    included = [c for row in rows for c in row["cases"]]
    totals = {
        "protocols": len(rows), "constants": sum(len(row["rules"]) for row in rows),
        "constants_passed": sum(row["passed"] for row in rows),
        "runtime_checks": sum(row["runtime"].get("tests", 0) for row in rows),
        "runtime_passed": sum(row["runtime"].get("passed", 0) for row in rows),
        "external_tests": sum(row["tests"] for row in external.values()),
        "external_passed": sum(row["passed"] for row in external.values()),
        "cases": len(included), "paired_cases": sum("candidate_junit_sha256" in c for c in included),
        "reports_passed": sum(c["status"] == "reports_passed" for c in included),
    }
    failed = (totals["constants"] != totals["constants_passed"] or totals["runtime_checks"] != totals["runtime_passed"]
              or any(c["status"] in ("regression_failed", "incomplete") or c.get("failed_suite_checks")
                     or ("candidate_junit_sha256" in c and c["status"] != "reports_passed") for c in included))
    failed = failed or any(row["failures"] or not row["passed"] for row in external.values())
    if any(row["runtime"]["status"] == "error" for row in rows):
        status = "runtime_error"
        failed = True
    elif failed:
        status = "checks_failed"
    elif totals["reports_passed"] < totals["cases"]:
        status = "coverage_incomplete"
    else:
        status = "reports_passed"
    report.update(totals=totals, status=status)
    write_report(out / "report.json", report)
    (out / "report.md").write_text(_markdown(report), encoding="utf-8")
    bindings = empty_mapping(selected)
    for row in bindings:
        case = cases[row["id"]]
        if "targets" in case:
            row.update(baseline_junit=case["baseline_junit"], candidate_junit=case["candidate_junit"],
                       targets=[t["test_id"] for t in case["targets"]])
    (out / "case_map.json").write_text(json.dumps(bindings, indent=2) + "\n", encoding="utf-8")
    return {"path": str(out), "status": status, **totals,
            "failed": failed or (require_coverage and status == "coverage_incomplete")}
