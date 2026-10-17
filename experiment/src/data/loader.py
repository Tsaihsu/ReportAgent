"""
Test artifact loader for ReportAgent.

Loads and normalizes test artifacts from the dataset into a unified MaterialIndex.
Supports multiple test tool output formats.
"""

from __future__ import annotations

import csv
import json
import os
import re
from io import StringIO
from pathlib import Path
from typing import Any, Optional

from ..utils.types import (
    CoverageData, DefectEntity, DefectSeverity, LintIssue,
    MaterialIndex, PerformanceMetric, SecurityIssue,
    TestCaseEntity, TestStatus,
)


class ArtifactLoader:
    """Load and parse test artifacts from a project directory."""

    def __init__(self, project_dir: Path):
        self.project_dir = Path(project_dir)
        self.artifacts_dir = self.project_dir / "artifacts"
        if not self.artifacts_dir.exists():
            raise FileNotFoundError(f"Artifacts directory not found: {self.artifacts_dir}")

    def load_all(self) -> MaterialIndex:
        """Load all artifacts and build a MaterialIndex."""
        index = MaterialIndex()
        index.raw_artifacts = {}

        for artifact_file in self.artifacts_dir.iterdir():
            if not artifact_file.is_file():
                continue

            name = artifact_file.name.lower()
            try:
                content = artifact_file.read_text(encoding="utf-8")
                index.raw_artifacts[artifact_file.name] = content

                if "pytest" in name and name.endswith(".json") and "frontend" not in name:
                    self._parse_pytest_json(content, index)
                elif "pytest_frontend" in name and name.endswith(".json"):
                    self._parse_pytest_json(content, index)
                elif "jest_test" in name and name.endswith(".json"):
                    self._parse_jest_json(content, index)
                elif "flutter_test" in name and name.endswith(".json"):
                    self._parse_flutter_test_json(content, index)
                elif "go_test_output" in name and name.endswith(".json"):
                    self._parse_go_test_json(content, index)
                elif "defect" in name and name.endswith(".json"):
                    self._parse_defects(content, index)
                elif "coverage" in name and name.endswith(".json"):
                    self._parse_coverage(content, index, artifact_file.name)
                elif "coverage" in name and name.endswith(".info"):
                    self._parse_coverage_lcov(content, index)
                elif "coverage" in name and name.endswith(".out"):
                    self._parse_coverage_go_out(content, index)
                elif "locust_performance" in name and name.endswith(".csv"):
                    self._parse_locust_csv(content, index)
                elif "locust_failures" in name and name.endswith(".csv"):
                    self._parse_locust_failures(content, index)
                elif name.endswith("_bench_output.txt"):
                    self._parse_go_test_bench(content, index)
                elif "bandit" in name and name.endswith(".json"):
                    self._parse_bandit(content, index)
                elif "eslint" in name and name.endswith(".json"):
                    self._parse_eslint(content, index)
                elif "golangci" in name and name.endswith(".json"):
                    self._parse_golangci_lint(content, index)
                elif "pylint" in name and name.endswith(".json"):
                    self._parse_pylint(content, index)
                elif "flutter_analyze" in name and name.endswith(".json"):
                    self._parse_flutter_analyze(content, index)

            except Exception as e:
                # Log parse errors but continue
                print(f"  [WARN] Failed to parse {artifact_file.name}: {e}")

        self._compute_execution_summary(index)
        return index

    # ── Pytest JSON ───────────────────────────────────────────────────────

    def _parse_pytest_json(self, content: str, index: MaterialIndex):
        data = json.loads(content)
        test_id_counter = len(index.test_cases)

        rep = data.get("report", data)
        tests = rep.get("tests", [])
        summary = rep.get("summary", {})

        for t in tests:
            nodeid = t.get("nodeid", f"test_{test_id_counter}")
            outcome = t.get("outcome", "passed")

            # Extract call duration
            call_info = t.get("call", {})
            duration = call_info.get("duration", 0.0) if isinstance(call_info, dict) else float(call_info or 0)

            # Extract error
            error_msg = None
            if outcome in ("failed", "error") and isinstance(call_info, dict):
                crash = call_info.get("crash", {})
                if crash and isinstance(crash, dict):
                    error_msg = crash.get("message", "")

            test_id_counter += 1
            index.test_cases.append(TestCaseEntity(
                id=f"TC-{test_id_counter:04d}",
                name=nodeid,
                status=self._map_test_status(outcome),
                duration=max(duration, 0.001),
                file_path=t.get("nodeid", "").split("::")[0] if "::" in t.get("nodeid", "") else "",
                error_message=error_msg,
            ))

        # Record the authoritative summary totals (may differ from the enumerated
        # tests array, e.g. Django TestCase classes not listed in detail output).
        if summary:
            index.execution_summary.setdefault("_pending", {})
            index.execution_summary["_pending"].setdefault("pytest_summary", {})
            index.execution_summary["_pending"]["pytest_summary"].update({
                "total": summary.get("total"),
                "passed": summary.get("passed"),
                "failed": summary.get("failed"),
                "skipped": summary.get("skipped"),
                "error": summary.get("error"),
                "xfailed": summary.get("xfailed"),
                "duration": summary.get("duration"),
            })

    # ── Jest JSON ─────────────────────────────────────────────────────────

    def _parse_jest_json(self, content: str, index: MaterialIndex):
        data = json.loads(content)
        test_id_counter = len(index.test_cases)
        test_results = data.get("testResults", [])

        for suite in test_results:
            for t in suite.get("assertionResults", []):
                status_str = t.get("status", "passed")
                test_id_counter += 1
                index.test_cases.append(TestCaseEntity(
                    id=f"TC-{test_id_counter:04d}",
                    name=t.get("fullName", t.get("title", "")),
                    status=self._map_test_status(status_str),
                    duration=(t.get("duration", 0) or 0) / 1000.0,  # Jest uses ms
                    file_path=suite.get("name", ""),
                    error_message="\n".join(t.get("failureMessages", [])) or None,
                ))

    # ── Flutter test JSON ─────────────────────────────────────────────────

    def _parse_flutter_test_json(self, content: str, index: MaterialIndex):
        data = json.loads(content)
        test_id_counter = len(index.test_cases)

        # Build a map from (suiteID, testID) -> outcome/error/skip, from testEvents.
        # testEvents keys: "success", "failure", "skipped", "error".
        event_map = {}
        events = data.get("testEvents", {})
        for result_key, result_list in events.items():
            if not isinstance(result_list, list):
                continue
            for ev in result_list:
                if not isinstance(ev, dict):
                    continue
                key = (ev.get("suiteID"), ev.get("testID"))
                # Success entries may be hidden (internal/loading tests); skip them.
                if result_key == "success" and ev.get("hidden"):
                    continue
                event_map[key] = {
                    "outcome": result_key,
                    "time": ev.get("time", 0),
                    "error": ev.get("error", ""),
                    "skip_reason": ev.get("skipReason", ""),
                }

        for suite in data.get("suites", []):
            suite_id = suite.get("id")
            for t in suite.get("tests", []):
                name = t.get("name", "")
                # Skip suite-level loading events
                if "loading" in name.lower():
                    continue

                test_id = t.get("id")
                ev_info = event_map.get((suite_id, test_id), {})
                outcome = ev_info.get("outcome") or "passed"
                error_msg = ev_info.get("error") or None
                skip_reason = ev_info.get("skip_reason") or None

                duration = 0.0
                test_start = t.get("testStart", [])
                if isinstance(test_start, list):
                    for ev in test_start:
                        if isinstance(ev, dict):
                            duration += ev.get("time", 0)
                elif isinstance(test_start, dict):
                    duration += test_start.get("time", 0)

                status = self._map_test_status(outcome)
                if status == TestStatus.SKIPPED and skip_reason:
                    error_msg = skip_reason

                test_id_counter += 1
                index.test_cases.append(TestCaseEntity(
                    id=f"TC-{test_id_counter:04d}",
                    name=name,
                    status=status,
                    duration=max(duration / 1000.0, 0.001),  # Flutter uses ms
                    error_message=error_msg,
                ))

    # ── Go test JSON ──────────────────────────────────────────────────────

    def _parse_go_test_json(self, content: str, index: MaterialIndex):
        test_id_counter = len(index.test_cases)
        test_results: dict[str, dict] = {}

        for line in content.strip().split("\n"):
            try:
                ev = json.loads(line)
                action = ev.get("Action", "")
                test_name = ev.get("Test", "")
                pkg = ev.get("Package", "")

                if not test_name:
                    continue

                key = f"{pkg}/{test_name}"
                if key not in test_results:
                    test_results[key] = {"name": key, "status": "passed", "duration": 0.0, "output": []}

                if action == "output":
                    output = ev.get("Output", "")
                    test_results[key]["output"].append(output)
                elif action == "fail":
                    test_results[key]["status"] = "failed"
                elif action == "pass":
                    test_results[key]["status"] = "passed"
                elif action == "skip":
                    test_results[key]["status"] = "skipped"
                if "Elapsed" in ev:
                    test_results[key]["duration"] = ev["Elapsed"]
            except json.JSONDecodeError:
                continue

        for key, info in test_results.items():
            test_id_counter += 1
            error_msg = "".join(info.get("output", [])) if info["status"] == "failed" else None
            index.test_cases.append(TestCaseEntity(
                id=f"TC-{test_id_counter:04d}",
                name=key,
                status=self._map_test_status(info["status"]),
                duration=info.get("duration", 0.001),
                error_message=error_msg,
            ))

    # ── Defect Records ────────────────────────────────────────────────────

    def _parse_defects(self, content: str, index: MaterialIndex):
        data = json.loads(content)
        defects = data if isinstance(data, list) else data.get("defects", data.get("results", []))

        for d in defects:
            index.defects.append(DefectEntity(
                id=d.get("id", ""),
                title=d.get("title", ""),
                severity=self._map_defect_severity(d.get("severity", "minor")),
                status=d.get("status", "open"),
                component=d.get("component", ""),
                root_cause=d.get("root_cause", ""),
                expected_behavior=d.get("expected_behavior", d.get("expected", "")),
                observed_behavior=d.get("observed_behavior", d.get("observed", "")),
                reproduction_steps=d.get("reproduction_steps", d.get("steps", [])),
                line_number=d.get("line_number", d.get("line")),
                file_path=d.get("component", ""),
            ))

    # ── Coverage ──────────────────────────────────────────────────────────

    def _parse_coverage(self, content: str, index: MaterialIndex, filename: str):
        data = json.loads(content)
        # coverage.py format
        if "totals" in data:
            files = data.get("files", {})
            for fp, info in files.items():
                s = info.get("summary", {})
                index.coverage_data.append(CoverageData(
                    file_path=fp,
                    lines_covered=s.get("covered_lines", 0),
                    lines_total=s.get("num_statements", 0),
                    branches_covered=s.get("covered_branches", 0),
                    branches_total=s.get("num_branches", 0),
                    percent_covered=s.get("percent_covered", 0),
                ))
        # Jest coverage format (per-file entries preserved).
        # In jest-coverage-summary, file paths are TOP-LEVEL keys alongside "total".
        elif "total" in data:
            for fp, f_info in data.items():
                if fp == "total" or not isinstance(f_info, dict):
                    continue
                l = f_info.get("lines", {})
                b = f_info.get("branches", {})
                total_lines = l.get("total", 0)
                covered_lines = l.get("covered", 0)
                index.coverage_data.append(CoverageData(
                    file_path=fp,
                    lines_covered=covered_lines,
                    lines_total=total_lines,
                    branches_covered=b.get("covered", 0),
                    branches_total=b.get("total", 0),
                    percent_covered=(covered_lines / total_lines * 100) if total_lines else 0.0,
                ))
            # Also record the overall aggregate for convenience.
            total = data.get("total", {})
            tl = total.get("lines", {})
            index.coverage_data.append(CoverageData(
                file_path="<overall>",
                lines_covered=tl.get("covered", 0),
                lines_total=tl.get("total", 0),
                branches_covered=total.get("branches", {}).get("covered", 0),
                branches_total=total.get("branches", {}).get("total", 0),
                percent_covered=tl.get("pct", 0),
            ))

    def _parse_coverage_lcov(self, content: str, index: MaterialIndex):
        """Parse LCOV .info format (P2 Flutter)."""
        current_file = None
        lines_total = lines_covered = 0
        for line in content.splitlines():
            line = line.strip()
            if line.startswith("SF:"):
                if current_file and lines_total > 0:
                    index.coverage_data.append(CoverageData(
                        file_path=current_file,
                        lines_covered=lines_covered,
                        lines_total=lines_total,
                        branches_covered=0,
                        branches_total=0,
                        percent_covered=(lines_covered / lines_total * 100) if lines_total else 0.0,
                    ))
                current_file = line[3:]
                lines_total = lines_covered = 0
            elif line.startswith("LF:"):
                lines_total = int(line[3:])
            elif line.startswith("LH:"):
                lines_covered = int(line[3:])
        # Flush the last file
        if current_file and lines_total > 0:
            index.coverage_data.append(CoverageData(
                file_path=current_file,
                lines_covered=lines_covered,
                lines_total=lines_total,
                branches_covered=0,
                branches_total=0,
                percent_covered=(lines_covered / lines_total * 100) if lines_total else 0.0,
            ))

    def _parse_coverage_go_out(self, content: str, index: MaterialIndex):
        """Parse Go coverprofile .out format correctly (counts are per-line, not per-row)."""
        rows = content.strip().split("\n")
        if rows and rows[0].startswith("mode:"):
            rows = rows[1:]
        # Group by file: accumulate covered statements and total statements.
        file_stats: dict[str, list[int]] = {}  # file -> [covered, total]
        for row in rows:
            row = row.strip()
            if not row:
                continue
            # Format: module/file.go:startline.startcol,endline.endcol numStmts count
            parts = row.split()
            if len(parts) < 3:
                continue
            loc, num_stmts_str, count_str = parts[0], parts[1], parts[2]
            try:
                num_stmts = int(num_stmts_str)
                count = int(count_str)
            except (ValueError, IndexError):
                continue
            # Extract file path (part before the colon)
            file_path = loc.rsplit(":", 1)[0] if ":" in loc else "<unknown>"
            stats = file_stats.setdefault(file_path, [0, 0])
            stats[1] += num_stmts
            if count > 0:
                stats[0] += num_stmts
        for fp, (covered, total) in file_stats.items():
            index.coverage_data.append(CoverageData(
                file_path=fp,
                lines_covered=covered,
                lines_total=total,
                branches_covered=0,
                branches_total=0,
                percent_covered=(covered / total * 100) if total else 0.0,
            ))

    # ── Locust Performance CSV ────────────────────────────────────────────

    def _parse_locust_csv(self, content: str, index: MaterialIndex):
        reader = csv.DictReader(StringIO(content))
        for row in reader:
            try:
                index.performance_metrics.append(PerformanceMetric(
                    endpoint=f"{row.get('Name', '')}",
                    method=row.get("Type", "GET"),
                    request_count=int(row.get("Request Count", 0)),
                    failure_count=int(row.get("Failure Count", 0)),
                    median_ms=float(row.get("Median Response Time", 0)),
                    avg_ms=float(row.get("Average Response Time", 0)),
                    p95_ms=float(row.get("95%", 0)),
                    p99_ms=float(row.get("99%", 0)),
                    max_ms=float(row.get("Max Response Time", 0)),
                    throughput_rps=float(row.get("Requests/s", 0)),
                ))
            except (ValueError, KeyError):
                continue

    def _parse_locust_failures(self, content: str, index: MaterialIndex):
        """Parse locust_failures.csv into performance metrics (error breakdown)."""
        reader = csv.DictReader(StringIO(content))
        for row in reader:
            try:
                endpoint = f"{row.get('Method', '')} {row.get('Name', '')}"
                error = row.get("Error", "")
                occurrences = int(row.get("Occurrences", 0))
                index.performance_metrics.append(PerformanceMetric(
                    endpoint=endpoint,
                    method="",
                    request_count=0,
                    failure_count=occurrences,
                    median_ms=0.0,
                    avg_ms=0.0,
                    p95_ms=0.0,
                    p99_ms=0.0,
                    max_ms=0.0,
                    throughput_rps=0.0,
                    metadata={"kind": "failure_detail", "error": error},
                ))
            except (ValueError, KeyError):
                continue

    # ── Go Benchmark ─────────────────────────────────────────────────────

    def _parse_go_test_bench(self, content: str, index: MaterialIndex):
        """Parse go test -bench output (go_test_bench_output.txt) into performance metrics."""
        benchmark_header = []
        for line in content.splitlines():
            line = line.strip()
            if line.startswith("Benchmark"):
                parts = line.split()
                # BenchmarkName-GOMAXPROCS  iters  ns/op  B/op  allocs/op
                if len(parts) >= 3:
                    name = parts[0]
                    iter_str = parts[1]
                    ns_op = parts[2]
                    b_op = parts[3] if len(parts) > 3 else "0"
                    allocs = parts[4] if len(parts) > 4 else "0"
                    try:
                        index.performance_metrics.append(PerformanceMetric(
                            endpoint=name,
                            method="benchmark",
                            request_count=int(iter_str.replace(",", "")),
                            failure_count=0,
                            median_ms=self._parse_go_ns(ns_op),
                            avg_ms=self._parse_go_ns(ns_op),
                            p95_ms=0.0,
                            p99_ms=0.0,
                            max_ms=0.0,
                            throughput_rps=0.0,
                            metadata={
                                "kind": "go_benchmark",
                                "ns_per_op": ns_op,
                                "bytes_per_op": b_op,
                                "allocs_per_op": allocs,
                            },
                        ))
                    except (ValueError, IndexError):
                        continue
            elif line.startswith("ok "):
                benchmark_header.append(line)

    # ── Security Scan ─────────────────────────────────────────────────────

    def _parse_bandit(self, content: str, index: MaterialIndex):
        data = json.loads(content)
        results = data.get("results", [])
        for r in results:
            index.security_issues.append(SecurityIssue(
                id=r.get("test_id", ""),
                title=r.get("issue_text", ""),
                severity=r.get("issue_severity", "LOW"),
                confidence=r.get("issue_confidence", "MEDIUM"),
                file_path=r.get("filename", ""),
                line_number=r.get("line_number", 0),
                cwe_id=r.get("issue_cwe", {}).get("id") if isinstance(r.get("issue_cwe"), dict) else None,
                description=r.get("issue_text", ""),
            ))

    # ── Lint Parsers ──────────────────────────────────────────────────────

    def _parse_eslint(self, content: str, index: MaterialIndex):
        data = json.loads(content)
        if isinstance(data, dict):
            data = data.get("messages", data.get("results", []))
        for item in data:
            for msg in item.get("messages", [item] if isinstance(item, dict) else []):
                index.lint_issues.append(LintIssue(
                    file_path=item.get("filePath", ""),
                    line=msg.get("line", 0),
                    column=msg.get("column", 0),
                    severity="warning" if msg.get("severity") == 1 else "error",
                    linter="eslint",
                    rule_id=msg.get("ruleId", ""),
                    message=msg.get("message", ""),
                ))

    def _parse_golangci_lint(self, content: str, index: MaterialIndex):
        data = json.loads(content)
        issues = data if isinstance(data, list) else data.get("Issues", [])
        for item in issues:
            pos = item.get("Pos", {})
            index.lint_issues.append(LintIssue(
                file_path=pos.get("Filename", ""),
                line=pos.get("Line", 0),
                column=pos.get("Column", 0),
                severity=item.get("Severity", "warning").lower(),
                linter=item.get("FromLinter", "golangci-lint"),
                rule_id=item.get("FromLinter", ""),
                message=item.get("Text", ""),
            ))

    def _parse_pylint(self, content: str, index: MaterialIndex):
        data = json.loads(content)
        for item in data:
            index.lint_issues.append(LintIssue(
                file_path=item.get("path", ""),
                line=item.get("line", 0),
                column=item.get("column", 0),
                severity=item.get("type", "warning"),
                linter="pylint",
                rule_id=item.get("symbol", item.get("message-id", "")),
                message=item.get("message", ""),
            ))

    def _parse_flutter_analyze(self, content: str, index: MaterialIndex):
        data = json.loads(content)
        errors = data.get("errors", data if isinstance(data, list) else [])
        for item in errors if isinstance(errors, list) else [errors]:
            index.lint_issues.append(LintIssue(
                file_path=item.get("file", ""),
                line=item.get("line", 0),
                column=item.get("column", 0),
                severity=item.get("severity", "warning"),
                linter="flutter_analyze",
                rule_id=item.get("code", ""),
                message=item.get("message", ""),
            ))

    # ── Helpers ───────────────────────────────────────────────────────────

    @staticmethod
    def _parse_go_ns(value: str) -> float:
        """Parse a Go benchmark ns/op value into milliseconds."""
        value = value.strip()
        if not value:
            return 0.0
        try:
            if value.endswith("ns/op"):
                v = float(value[:-5].replace(",", ""))
                return v / 1_000_000.0
            if value.endswith("µs/op"):
                v = float(value[:-5].replace(",", ""))
                return v / 1_000.0
            if value.endswith("ms/op"):
                v = float(value[:-5].replace(",", ""))
                return v
            return float(value.replace(",", "")) / 1_000_000.0
        except ValueError:
            return 0.0

    def _compute_execution_summary(self, index: MaterialIndex):
        status_counts = index.get_tests_by_status()
        total = index.total_tests + sum(status_counts.values())
        # Recompute from test_cases
        tc_status = {}
        for tc in index.test_cases:
            tc_status[tc.status.value] = tc_status.get(tc.status.value, 0) + 1
        index.execution_summary = {
            "total_tests": len(index.test_cases),
            "by_status": tc_status,
            "total_defects": index.total_defects,
            "by_severity": index.get_defects_by_severity(),
            "pass_rate": index.pass_rate,
            "overall_coverage": index.overall_coverage,
        }

    @staticmethod
    def _map_test_status(outcome: str) -> TestStatus:
        mapping = {
            "passed": TestStatus.PASSED, "pass": TestStatus.PASSED,
            "failed": TestStatus.FAILED, "fail": TestStatus.FAILED,
            "failure": TestStatus.FAILED,
            "skipped": TestStatus.SKIPPED, "skip": TestStatus.SKIPPED,
            "error": TestStatus.ERROR,
            "xfailed": TestStatus.XFAILED, "xpassed": TestStatus.PASSED,
            "pending": TestStatus.SKIPPED, "todo": TestStatus.SKIPPED,
        }
        return mapping.get(outcome.lower(), TestStatus.PASSED)

    @staticmethod
    def _map_defect_severity(severity: str) -> DefectSeverity:
        mapping = {
            "critical": DefectSeverity.CRITICAL,
            "high": DefectSeverity.HIGH,
            "major": DefectSeverity.MAJOR,
            "medium": DefectSeverity.MEDIUM,
            "minor": DefectSeverity.MINOR,
            "low": DefectSeverity.LOW,
            "info": DefectSeverity.LOW, "suggestion": DefectSeverity.LOW,
        }
        return mapping.get(severity.lower(), DefectSeverity.MINOR)
