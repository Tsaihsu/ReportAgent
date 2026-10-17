#!/usr/bin/env python3
"""
Single-Pass baseline for software test report generation.

Definition (per paper): concatenate all test artifacts of a project into a single
context, then generate the IEEE 829 report in ONE inference call. No retrieval,
no tools, no verification.

This is a self-contained script. It does NOT import the ReportAgent
orchestrator/agents code — it only calls the DeepSeek chat API directly.

Usage:
    python single_pass.py --project P1_social_app [--model deepseek-v4-flash]
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

import requests

# ── tiny .env loader (self-contained) ──────────────────────────────────
def load_env(path: str = ".env") -> dict[str, str]:
    result: dict[str, str] = {}
    p = Path(path)
    if not p.exists():
        return result
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" in line:
            k, _, v = line.partition("=")
            result[k.strip()] = v.strip().strip('"').strip("'")
    return result


# ── artifact -> text extractors ─────────────────────────────────────────
def fmt_test_report(data: dict) -> str:
    """Render a pytest-json report (backend or frontend) as readable text."""
    rep = data.get("report", data)
    summary = rep.get("summary", {})
    lines = [
        "== Test Execution Summary ==",
        f"  total={summary.get('total')} passed={summary.get('passed')} "
        f"failed={summary.get('failed')} skipped={summary.get('skipped')} "
        f"error={summary.get('error')} xfailed={summary.get('xfailed')} "
        f"duration={summary.get('duration')}s",
    ]
    for t in rep.get("tests", []):
        nodeid = t.get("nodeid", "?")
        outcome = t.get("outcome", "?")
        lines.append(f"  [{outcome}] {nodeid}")
    return "\n".join(lines)


def fmt_defects(data: list) -> str:
    lines = ["== Defect Records =="]
    for d in data:
        lines.append(
            f"  {d.get('id')} | sev={d.get('severity')} | {d.get('title')} "
            f"| component={d.get('component')}"
        )
    return "\n".join(lines)


def fmt_bandit(data: dict) -> str:
    lines = ["== Bandit Security Scan =="]
    metrics = data.get("metrics", {}).get("_totals", {})
    lines.append(
        f"  severity: HIGH={metrics.get('SEVERITY.HIGH')} "
        f"MEDIUM={metrics.get('SEVERITY.MEDIUM')} LOW={metrics.get('SEVERITY.LOW')}"
    )
    for r in data.get("results", []):
        lines.append(
            f"  [{r.get('severity')}/{r.get('confidence')}] {r.get('test_id')} "
            f"{r.get('filename')}:{r.get('line_number')} CWE-{r.get('issue_cwe')} "
            f"- {r.get('issue_text')}"
        )
    return "\n".join(lines)


def fmt_coverage(data: dict) -> str:
    lines = ["== Coverage =="]
    totals = data.get("totals", {})
    lines.append(
        f"  statements={totals.get('num_statements')} covered={totals.get('covered_lines')} "
        f"missing={totals.get('missing_lines')} line_pct={totals.get('percent_covered')} "
        f"branches={totals.get('num_branches')} branch_pct={totals.get('percent_branches_covered')}"
    )
    for fp, info in data.get("files", {}).items():
        s = info.get("summary", {})
        lines.append(
            f"  {fp}: {s.get('percent_covered')}% "
            f"({s.get('covered_lines')}/{s.get('num_statements')})"
        )
    return "\n".join(lines)


def fmt_locust_perf(text: str) -> str:
    return "== Locust Performance Stats (CSV) ==\n" + text.strip()


def fmt_locust_failures(text: str) -> str:
    return "== Locust Failures (CSV) ==\n" + text.strip()


def load_artifacts(project_dir: Path) -> str:
    """Load all artifacts and render them into one concatenated context string."""
    artifacts_dir = project_dir / "artifacts"
    blocks: list[str] = []
    for f in sorted(artifacts_dir.iterdir()):
        if not f.is_file():
            continue
        name = f.name
        try:
            if name.startswith("pytest") and name.endswith(".json"):
                blocks.append(fmt_test_report(json.loads(f.read_text(encoding="utf-8"))))
            elif name == "defect_records.json":
                blocks.append(fmt_defects(json.loads(f.read_text(encoding="utf-8"))))
            elif name == "bandit_security_report.json":
                blocks.append(fmt_bandit(json.loads(f.read_text(encoding="utf-8"))))
            elif name == "coverage.json":
                blocks.append(fmt_coverage(json.loads(f.read_text(encoding="utf-8"))))
            elif name == "locust_performance_stats.csv":
                blocks.append(fmt_locust_perf(f.read_text(encoding="utf-8")))
            elif name == "locust_failures.csv":
                blocks.append(fmt_locust_failures(f.read_text(encoding="utf-8")))
            else:
                blocks.append(f"== {name} ==\n{f.read_text(encoding='utf-8')}")
        except Exception as e:
            blocks.append(f"== {name} ==\n[ERROR parsing: {e}]")
    return "\n\n".join(blocks)


SYSTEM_PROMPT = (
    "You are a senior software test engineer. Read the provided test artifacts "
    "and write a complete, professional software test report following the "
    "IEEE 829 standard, in a SINGLE response. Every number in your report MUST "
    "come from the provided artifacts. Do NOT invent, estimate, or fabricate any "
    "data. If data for a section is missing from the artifacts, state 'Data not "
    "available in artifacts' explicitly. Be analytical: explain what the numbers "
    "mean, identify trends and causes, and give prioritized recommendations. "
    "Cover ALL of the following in one response: document control, executive "
    "summary, introduction, test environment, test execution summary, defect "
    "analysis, security findings, coverage analysis, performance results, quality "
    "assessment, recommendations, conclusion. Be thorough but concise so the "
    "entire report fits in one response. Output the full report in Markdown."
)


def build_prompt(project_name: str, context: str) -> str:
    return (
        f"Project: {project_name}\n\n"
        "Below are ALL test artifacts for this project. They are the sole source "
        "of truth. Use them to write the IEEE 829 test report.\n\n"
        "==================== ARTIFACTS ====================\n"
        f"{context}\n"
        "==================== END ARTIFACTS ====================\n\n"
        "Write the complete IEEE 829 software test report in Markdown now."
    )


def main():
    parser = argparse.ArgumentParser(description="Single-Pass baseline")
    parser.add_argument("--project", required=True, help="Project dir name under dataset/software/")
    parser.add_argument("--model", default="deepseek-v4-flash")
    parser.add_argument("--dataset", default="../dataset/software")
    parser.add_argument("--output", default="./runs_single_pass")
    parser.add_argument("--max-tokens", type=int, default=40000)
    args = parser.parse_args()

    env = load_env(".env")
    api_key = env.get("DEEPSEEK_API_KEY") or os.getenv("DEEPSEEK_API_KEY")
    if not api_key:
        print("[ERROR] No DEEPSEEK_API_KEY in .env or env")
        sys.exit(1)
    api_base = env.get("DEEPSEEK_BASE_URL") or "https://api.deepseek.com/v1"

    proj_root = Path(args.dataset) / args.project
    if not proj_root.exists():
        print(f"[ERROR] Project not found: {proj_root}")
        sys.exit(1)

    # Load & concatenate all artifacts
    print(f"Loading artifacts from {proj_root}/artifacts ...")
    context = load_artifacts(proj_root)
    print(f"Context assembled: {len(context)} chars, ~{len(context)//4} tokens")

    prompt = build_prompt(args.project, context)

    # Single LLM call (streaming to avoid long non-stream hang)
    payload = {
        "model": args.model,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.3,
        "max_tokens": args.max_tokens,
        "stream": True,
    }
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    url = f"{api_base}/chat/completions"

    print(f"Calling {args.model} (single pass, streaming) ...")
    start = time.time()
    resp = requests.post(url, headers=headers, json=payload, timeout=600, stream=True)
    if resp.status_code != 200:
        print(f"[ERROR] API error: {resp.status_code} {resp.text[:300]}")
        sys.exit(1)
    chunks: list[str] = []
    input_tokens = output_tokens = 0
    for line in resp.iter_lines(decode_unicode=True):
        if not line or not line.startswith("data:"):
            continue
        data_str = line[5:].strip()
        if data_str == "[DONE]":
            break
        try:
            event = json.loads(data_str)
        except json.JSONDecodeError:
            continue
        if usage := event.get("usage"):
            input_tokens = usage.get("prompt_tokens", input_tokens)
            output_tokens = usage.get("completion_tokens", output_tokens)
        delta = event.get("choices", [{}])[0].get("delta", {})
        text = delta.get("content", "")
        if text:
            chunks.append(text)
    elapsed = time.time() - start
    report = "".join(chunks)
    if not report:
        print(f"[ERROR] Empty report received. Response status={resp.status_code}")
        sys.exit(1)
    print(f"Done in {elapsed:.1f}s | in={input_tokens} out={output_tokens} | {len(report)} chars")

    # Save
    out_dir = Path(args.output) / args.project
    out_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    report_path = out_dir / f"single_pass_report_{ts}.md"
    report_path.write_text(report, encoding="utf-8")
    meta = {
        "project": args.project,
        "model": args.model,
        "provider": "deepseek",
        "timestamp": datetime.now().isoformat(),
        "duration_seconds": round(elapsed, 2),
        "input_tokens": usage.get("prompt_tokens"),
        "output_tokens": usage.get("completion_tokens"),
        "context_chars": len(context),
        "context_tokens_est": len(context) // 4,
        "report_path": str(report_path),
    }
    (out_dir / f"single_pass_meta_{ts}.json").write_text(
        json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    print(f"Report saved: {report_path}")
    print(f"Meta saved:   {out_dir / f'single_pass_meta_{ts}.json'}")


if __name__ == "__main__":
    main()