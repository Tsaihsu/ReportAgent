"""
PlanningAgent - Analyzes test materials and creates a detailed ReportBlueprint.

This agent is the first step in the ReportAgent multi-agent pipeline for automated
software test report generation. It examines all available materials (test artifacts
in MaterialIndex, requirements specification, and optional reference document) and
produces a complete, chapter-level blueprint that guides all downstream agents.

IEEE 829 Reference:
- IEEE 829-2008: Standard for Software and System Test Documentation
- Key document types: Master Test Plan (MTP), Level Test Plan (LTP),
  Level Test Design (LTD), Level Test Case (LTC), Level Test Procedure (LTPR),
  Test Summary Report (TSR), Anomaly Report (AR)
- This agent produces blueprints aligned with the Test Summary Report structure
  while incorporating key elements from Test Plans when data is available.
"""

from __future__ import annotations

import json
import re
import time
from typing import Any, Optional

from ..utils.types import (
    ReportBlueprint,
    SectionSpec,
    DataMapping,
    ChartSpec,
    TextOutline,
    MaterialIndex,
    ReportType,
    SectionPriority,
    GenerationStrategy,
    NarrativeRole,
    AgentState,
    AgentTransition,
)
from ..llm.client import LLMClient, LLMResponse
from ..utils.logger import ReportAgentLogger


# ── IEEE 829 System Prompt ─────────────────────────────────────────────────────

_PLANNING_SYSTEM_PROMPT = """You are the PlanningAgent of ReportAgent, a multi-agent system for automated software test report generation. Your role is to analyze test materials and produce a complete, structured ReportBlueprint in JSON format.

## Your Task

Given a requirements specification, a summary of all available test artifacts (MaterialIndex), and an optional reference document, you must:

1. Determine the **report type**, **target audience**, and **purpose** based on the requirements.
2. Design a **section inventory** of 10-15 sections aligned with IEEE 829-2008 Test Summary Report structure, supplemented by IEEE 829 Test Plan elements where relevant.
3. For each section, identify **data mappings** -- which parts of the MaterialIndex provide the data needed to write that section.
4. Plan **charts and tables** for data-dense sections.
5. Create **narrative outlines** specifying the rhetorical role sequence for each section.
6. Assign an appropriate **generation strategy** to each section.

## CRITICAL: Section Ordering
- CONCLUSION sections (Executive Summary, Comprehensive Assessment, Recommendations,
  Lessons Learned, Quality Self-Assessment) MUST be placed at the END of the
  sections array. They depend on findings from earlier sections.
- NARRATIVE sections (Introduction, Test Environment) go FIRST — they set context.
- DATA_DENSE sections (Defect Analysis, Coverage, Performance, Security) go in
  the MIDDLE — they provide the factual foundation.
- This ordering ensures the Writer has access to earlier sections as context
  when writing later synthesis sections.
- sections should appear in the array in the order they will be written.
- Set `cross_references` on CONCLUSION sections to reference the section_ids
  they depend on (e.g., "depends_on: [defect_analysis, coverage_analysis]").

## IEEE 829-2008 Reference Knowledge

### Core Test Summary Report (TSR) Structure:
- **Test Summary Report Identifier** -- unique document ID
- **Summary** -- executive-level overview of test results, pass/fail verdict
- **Variances** -- deviations from the test plan, waivers, exceptions
- **Comprehensive Assessment** -- overall quality evaluation with metrics
- **Summary of Results** -- per-test-item or per-feature pass/fail counts
- **Evaluation** -- detailed analysis: coverage, defect trends, performance
- **Planned vs Actual** -- schedule/budget/resource variance
- **Environmental Summary** -- test environment observations
- **Incident Summary** -- anomaly/defect summaries by severity
- **Approvals** -- sign-off status

### Supplementary Sections for Rich Reports (when data available):
- **Introduction & Scope** -- project context, what was tested
- **Test Environment** -- hardware, software, network configuration
- **Test Execution Details** -- run-by-run breakdown with timing
- **Detailed Defect Analysis** -- defect distribution by component/severity/root cause
- **Code Coverage Analysis** -- line/branch coverage with gaps
- **Performance Analysis** -- latency, throughput, resource utilization
- **Security Scan Results** -- vulnerabilities by severity and CWE
- **Code Quality Assessment** -- lint/static analysis findings
- **Traceability Matrix** -- requirements-to-test-case mapping
- **Risk Assessment** -- residual risks from uncovered areas, known defects
- **Recommendations** -- actionable improvements for next cycle
- **Lessons Learned** -- process observations
- **Appendix: Raw Data** -- detailed tables too large for body

### Section-to-Strategy Mapping:
- **DATA_DENSE**: Test Execution Details, Defect Analysis, Coverage Analysis, Performance Analysis, Security Results, Code Quality -- sections driven primarily by quantitative data, charts, and tables.
- **NARRATIVE**: Introduction, Test Environment, Variances, Incident Summary -- sections driven by prose descriptions and contextual explanation.
- **CONCLUSION**: Executive Summary, Comprehensive Assessment, Recommendations, Lessons Learned -- sections that synthesize findings into judgments and action items.
- **HISTORICAL_UPDATE**: Planned vs Actual -- sections that compare current results against historical baselines or prior reports.

## MaterialIndex Data Categories

The MaterialIndex is a normalized container with these fields:
- `test_cases`: list of TestCaseEntity (id, name, status, duration, component, file_path, error_message)
- `defects`: list of DefectEntity (id, title, severity, status, component, root_cause, expected_behavior, observed_behavior, reproduction_steps)
- `performance_metrics`: list of PerformanceMetric (endpoint, method, request_count, failure_count, median_ms, avg_ms, p95_ms, p99_ms, max_ms, throughput_rps)
- `coverage_data`: list of CoverageData (file_path, lines_covered, lines_total, branches_covered, branches_total, percent_covered)
- `security_issues`: list of SecurityIssue (id, title, severity, confidence, file_path, line_number, cwe_id, description)
- `lint_issues`: list of LintIssue (file_path, line, column, severity, linter, rule_id, message)
- `execution_summary`: dict with total_tests, by_status, total_defects, by_severity, pass_rate, overall_coverage
- `semantic_links`: list of requirement-to-test mappings
- `raw_artifacts`: dict of filename -> raw content

## Output Format

Return valid JSON ONLY (no markdown fences, no extra text). The JSON must match this structure exactly:

```json
{
  "report_type": "<system_test|acceptance_test|performance_test|integration_test>",
  "title": "<generated report title>",
  "audience": "<target audience description>",
  "purpose": "<concise statement of report purpose>",
  "sections": [
    {
      "section_id": "<snake_case_identifier>",
      "title": "<human readable section title>",
      "section_number": "<hierarchical number e.g. 1.0, 2.1, 3.2.4>",
      "priority": "<mandatory|recommended|optional>",
      "generation_strategy": "<DATA_DENSE|NARRATIVE|CONCLUSION|HISTORICAL_UPDATE>",
      "data_mappings": [
        {
          "requirement": "<what this data fulfills>",
          "data_slice": "<MaterialIndex path e.g. execution_summary.by_status>",
          "confidence": <0.0-1.0>,
          "found": <true|false>,
          "description": "<human explanation>"
        }
      ],
      "chart_plans": [
        {
          "chart_type": "<bar|line|pie|table|histogram|radar>",
          "title": "<chart title>",
          "data_references": ["<MaterialIndex path>"],
          "columns": ["<column names for tables>"]
        }
      ],
      "text_outline": [
        {
          "role": "<overview|detail|problem_focus|comparison>",
          "key_points": ["<bullet point 1>", "<bullet point 2>"],
          "data_dependencies": ["<MaterialIndex path>"]
        }
      ],
      "content_requirements": "<specific instructions for the Writer agent>",
      "cross_references": ["<section_id>"],
      "emphasis_level": <1-5>
    }
  ]
}
```

## Rules

1. Include exactly the sections that the available data supports. If there are no performance metrics, skip the Performance Analysis section.
2. Section numbering must be hierarchical (1.0, 2.0, 2.1, 2.2, 3.0, etc.).
3. Every DATA_DENSE section MUST have at least one chart_plan.
4. Every section MUST have at least one data_mapping and text_outline.
5. section_id values must be snake_case and unique.
6. confidence values in data_mappings should reflect whether the data actually exists in the MaterialIndex.
7. If data for a mapping is NOT found in the MaterialIndex, set "found": false and lower the confidence.
8. The total number of sections should be between 15 and 25.
9. The emphasis_level scale: 1=low detail needed, 3=normal detail, 5=maximum detail/critical section.
10. cross_references should reference other section_ids for traceability."""


# ── Material Summary Builder ────────────────────────────────────────────────────

def _build_material_summary(material_index: MaterialIndex) -> str:
    """Build a concise text summary of the MaterialIndex for the LLM prompt.

    This distills the MaterialIndex into key statistics and patterns that
    the LLM needs to design an effective report blueprint, without
    overwhelming it with raw data.

    Args:
        material_index: The normalized test artifact collection.

    Returns:
        A human-readable summary string.
    """
    lines: list[str] = []

    # ── Test Execution Summary ──────────────────────────────────────────
    lines.append("## Test Execution Summary")
    lines.append(f"  Total test cases: {material_index.total_tests}")
    status_dist = material_index.get_tests_by_status()
    for status, count in sorted(status_dist.items()):
        pct = (count / max(material_index.total_tests, 1)) * 100
        lines.append(f"    {status}: {count} ({pct:.1f}%)")
    lines.append(f"  Overall pass rate: {material_index.pass_rate * 100:.1f}%")
    lines.append("")

    # Top failing tests
    failed_tcs = [tc for tc in material_index.test_cases if tc.status.value in ("failed", "error")]
    if failed_tcs:
        lines.append("  Top failing test cases (by error):")
        for tc in failed_tcs[:5]:
            err = (tc.error_message or "No error message")[:120]
            lines.append(f"    - {tc.name}: {err}")
        lines.append("")

    # ── Defect Summary ──────────────────────────────────────────────────
    lines.append("## Defect Summary")
    lines.append(f"  Total defects: {material_index.total_defects}")
    lines.append(f"  Critical defects: {material_index.critical_defects}")
    sev_dist = material_index.get_defects_by_severity()
    for sev, count in sorted(sev_dist.items()):
        lines.append(f"    {sev}: {count}")
    comp_dist = material_index.get_defects_by_component()
    if comp_dist:
        lines.append("  Defects by component:")
        for comp, count in sorted(comp_dist.items(), key=lambda x: -x[1]):
            lines.append(f"    {comp}: {count}")
    lines.append("")

    # Top defects
    for d in material_index.defects[:5]:
        lines.append(f"  - [{d.severity.value.upper()}] [{d.component}] {d.title}")
        lines.append(f"    Root cause: {d.root_cause[:150]}")
    if len(material_index.defects) > 5:
        lines.append(f"  ... and {len(material_index.defects) - 5} more defects")
    lines.append("")

    # ── Code Coverage ───────────────────────────────────────────────────
    lines.append("## Code Coverage")
    lines.append(f"  Overall coverage: {material_index.overall_coverage * 100:.1f}%")
    if material_index.coverage_data:
        file_count = len(material_index.coverage_data)
        lines.append(f"  Files with coverage data: {file_count}")
        # Show low-coverage files
        low_cov = [c for c in material_index.coverage_data if c.percent_covered < 80.0]
        if low_cov:
            lines.append(f"  Files below 80% coverage: {len(low_cov)}")
            for c in sorted(low_cov, key=lambda x: x.percent_covered)[:5]:
                lines.append(
                    f"    {c.file_path}: {c.percent_covered:.1f}% "
                    f"({c.lines_covered}/{c.lines_total} lines)"
                )
    lines.append("")

    # ── Performance Metrics ─────────────────────────────────────────────
    if material_index.performance_metrics:
        lines.append("## Performance Metrics")
        lines.append(f"  Endpoints measured: {len(material_index.performance_metrics)}")
        for pm in material_index.performance_metrics[:10]:
            lines.append(
                f"    {pm.method} {pm.endpoint}: "
                f"median={pm.median_ms:.1f}ms, avg={pm.avg_ms:.1f}ms, "
                f"p95={pm.p95_ms:.1f}ms, p99={pm.p99_ms:.1f}ms, "
                f"failures={pm.failure_count}/{pm.request_count}, "
                f"throughput={pm.throughput_rps:.1f} rps"
            )
        lines.append("")

    # ── Security Issues ─────────────────────────────────────────────────
    if material_index.security_issues:
        lines.append("## Security Issues")
        lines.append(f"  Total issues: {len(material_index.security_issues)}")
        sev_sec: dict[str, int] = {}
        for si in material_index.security_issues:
            sev_sec[si.severity] = sev_sec.get(si.severity, 0) + 1
        for sev, count in sorted(sev_sec.items()):
            lines.append(f"    {sev}: {count}")
        for si in material_index.security_issues[:5]:
            cwe = f" [CWE-{si.cwe_id}]" if si.cwe_id else ""
            lines.append(f"  - [{si.severity}] {si.title} in {si.file_path}:{si.line_number}{cwe}")
        lines.append("")

    # ── Lint / Code Quality Issues ──────────────────────────────────────
    if material_index.lint_issues:
        lines.append("## Code Quality (Lint) Issues")
        lines.append(f"  Total lint issues: {len(material_index.lint_issues)}")
        linter_dist: dict[str, int] = {}
        sev_lint: dict[str, int] = {}
        for li in material_index.lint_issues:
            linter_dist[li.linter] = linter_dist.get(li.linter, 0) + 1
            sev_lint[li.severity] = sev_lint.get(li.severity, 0) + 1
        lines.append(f"  By linter: {json.dumps(linter_dist)}")
        lines.append(f"  By severity: {json.dumps(sev_lint)}")
        lines.append("")

    # ── Raw Artifacts Inventory ─────────────────────────────────────────
    if material_index.raw_artifacts:
        lines.append("## Raw Artifact Files Available")
        for name in sorted(material_index.raw_artifacts.keys()):
            size = len(material_index.raw_artifacts[name])
            lines.append(f"    {name} ({size} chars)")
        lines.append("")

    # ── Semantic Links ──────────────────────────────────────────────────
    if material_index.semantic_links:
        lines.append("## Requirement-to-Test Traceability")
        lines.append(f"  Traceability links: {len(material_index.semantic_links)}")
        for link in material_index.semantic_links[:5]:
            lines.append(f"    {json.dumps(link)}")
        lines.append("")

    return "\n".join(lines)


# ── JSON Extraction Helper ──────────────────────────────────────────────────────

def _extract_json_from_llm_response(content: str) -> dict[str, Any]:
    """Extract a JSON object from LLM response text.

    Handles cases where the LLM wraps JSON in markdown fences, includes
    trailing text, or prefixes with explanatory prose.

    Args:
        content: Raw LLM response text.

    Returns:
        Parsed JSON dict.

    Raises:
        ValueError: If no valid JSON object can be extracted.
    """
    # Strip leading/trailing whitespace
    content = content.strip()

    # Attempt 1: Direct parse
    try:
        return json.loads(content)
    except json.JSONDecodeError:
        pass

    # Attempt 2: Extract from markdown code fences (```json ... ```)
    fence_pattern = re.compile(r"```(?:json)?\s*([\s\S]*?)```")
    matches = fence_pattern.findall(content)
    for match in matches:
        try:
            return json.loads(match.strip())
        except json.JSONDecodeError:
            continue

    # Attempt 3: Find outermost JSON object braces
    # Match balanced braces
    brace_depth = 0
    json_start = -1
    json_end = -1
    for i, ch in enumerate(content):
        if ch == "{":
            if brace_depth == 0:
                json_start = i
            brace_depth += 1
        elif ch == "}":
            brace_depth -= 1
            if brace_depth == 0 and json_start >= 0:
                json_end = i
                break

    if json_start >= 0 and json_end > json_start:
        candidate = content[json_start : json_end + 1]
        try:
            return json.loads(candidate)
        except json.JSONDecodeError:
            pass

    raise ValueError(
        "Failed to extract valid JSON from LLM response. "
        f"Response preview: {content[:500]}"
    )


# ── Blueprint Builder ───────────────────────────────────────────────────────────

def _parse_blueprint_from_json(data: dict[str, Any]) -> ReportBlueprint:
    """Convert the parsed LLM JSON into a typed ReportBlueprint.

    Performs validation on each section and supplies safe defaults for
    any missing or malformed fields.

    Args:
        data: Parsed JSON dict from the LLM.

    Returns:
        A fully-populated ReportBlueprint.

    Raises:
        ValueError: If the JSON is missing required top-level fields.
    """
    # ── Top-level fields ────────────────────────────────────────────────
    report_type_raw = data.get("report_type", "system_test")
    try:
        report_type = ReportType(report_type_raw)
    except ValueError:
        report_type = ReportType.SYSTEM_TEST

    title = str(data.get("title", "Software Test Report"))
    audience = str(data.get("audience", "Development Team and QA Stakeholders"))
    purpose = str(data.get("purpose", "Evaluate software quality based on test execution results."))

    # ── Parse sections ──────────────────────────────────────────────────
    raw_sections: list[dict] = data.get("sections", [])
    section_specs: list[SectionSpec] = []

    for raw_sec in raw_sections:
        try:
            section_spec = _parse_section_from_dict(raw_sec)
            section_specs.append(section_spec)
        except Exception as exc:
            # If a single section fails to parse, log and skip it rather
            # than failing the entire blueprint.
            section_id = raw_sec.get("section_id", "unknown")
            print(f"  [WARN] Failed to parse section '{section_id}': {exc}")
            continue

    if not section_specs:
        raise ValueError(
            "No valid sections were parsed from the LLM response. "
            "The LLM may have returned malformed section data."
        )

    # ── Metadata ────────────────────────────────────────────────────────
    metadata = data.get("metadata", {})
    metadata.setdefault("generated_by", "PlanningAgent")
    metadata.setdefault("total_sections", len(section_specs))
    metadata.setdefault("section_count_by_strategy", {
        s: sum(1 for sec in section_specs if sec.generation_strategy.value == s)
        for s in GenerationStrategy
    })

    return ReportBlueprint(
        report_type=report_type,
        title=title,
        audience=audience,
        sections=section_specs,
        metadata=metadata,
    )


def _parse_section_from_dict(raw: dict[str, Any]) -> SectionSpec:
    """Parse a single section dictionary into a SectionSpec.

    Args:
        raw: Raw dict for one section from the LLM JSON.

    Returns:
        A validated SectionSpec.
    """
    section_id = str(raw.get("section_id", f"section_{int(time.time() * 1000)}"))
    section_id = re.sub(r"[^a-z0-9_]", "_", section_id.lower().strip())

    title = str(raw.get("title", "Untitled Section"))
    section_number = str(raw.get("section_number", "?.?"))

    # ── Priority ────────────────────────────────────────────────────────
    priority_raw = str(raw.get("priority", "recommended")).lower()
    try:
        priority = SectionPriority(priority_raw)
    except ValueError:
        priority = SectionPriority.RECOMMENDED

    # ── Generation Strategy ─────────────────────────────────────────────
    strategy_raw = str(raw.get("generation_strategy", "NARRATIVE")).upper()
    try:
        generation_strategy = GenerationStrategy(strategy_raw)
    except ValueError:
        generation_strategy = GenerationStrategy.NARRATIVE

    # ── Data Mappings ───────────────────────────────────────────────────
    data_mappings: list[DataMapping] = []
    for dm_raw in raw.get("data_mappings", []):
        data_mappings.append(DataMapping(
            requirement=str(dm_raw.get("requirement", "")),
            data_slice=str(dm_raw.get("data_slice", "")),
            confidence=float(dm_raw.get("confidence", 0.5)),
            found=bool(dm_raw.get("found", True)),
            description=str(dm_raw.get("description", "")),
        ))

    # Ensure every section has at least one data mapping
    if not data_mappings:
        data_mappings.append(DataMapping(
            requirement="General section content",
            data_slice="material_index.execution_summary",
            confidence=0.3,
            found=False,
            description=f"Fallback mapping for section '{section_id}'",
        ))

    # ── Chart Plans ─────────────────────────────────────────────────────
    chart_plans: list[ChartSpec] = []
    for cp_raw in raw.get("chart_plans", []):
        chart_plans.append(ChartSpec(
            chart_type=str(cp_raw.get("chart_type", "table")),
            title=str(cp_raw.get("title", "Untitled Chart")),
            data_references=[
                str(r) for r in cp_raw.get("data_references", [])
            ],
            columns=[
                str(c) for c in cp_raw.get("columns", [])
            ],
        ))

    # ── Text Outline ────────────────────────────────────────────────────
    text_outline: list[TextOutline] = []
    for to_raw in raw.get("text_outline", []):
        role_raw = str(to_raw.get("role", "overview")).lower()
        try:
            role = NarrativeRole(role_raw)
        except ValueError:
            role = NarrativeRole.OVERVIEW

        text_outline.append(TextOutline(
            role=role,
            key_points=[str(kp) for kp in to_raw.get("key_points", [])],
            data_dependencies=[
                str(d) for d in to_raw.get("data_dependencies", [])
            ],
        ))

    # Ensure every section has at least one text outline
    if not text_outline:
        text_outline.append(TextOutline(
            role=NarrativeRole.OVERVIEW,
            key_points=["Section content to be generated based on available data."],
            data_dependencies=["material_index.execution_summary"],
        ))

    # ── Remaining fields ────────────────────────────────────────────────
    formatting_constraints: dict = raw.get("formatting_constraints", {})
    if not isinstance(formatting_constraints, dict):
        formatting_constraints = {}

    cross_references: list[str] = [
        str(cr) for cr in raw.get("cross_references", [])
    ]

    content_requirements = str(raw.get("content_requirements", ""))
    emphasis_level = max(1, min(5, int(raw.get("emphasis_level", 3))))

    metadata: dict = raw.get("metadata", {})
    if not isinstance(metadata, dict):
        metadata = {}

    return SectionSpec(
        section_id=section_id,
        title=title,
        section_number=section_number,
        priority=priority,
        generation_strategy=generation_strategy,
        data_mappings=data_mappings,
        chart_plans=chart_plans,
        text_outline=text_outline,
        formatting_constraints=formatting_constraints,
        cross_references=cross_references,
        content_requirements=content_requirements,
        emphasis_level=emphasis_level,
        metadata=metadata,
    )


# ── PlanningAgent ───────────────────────────────────────────────────────────────

class PlanningAgent:
    """Analyzes test materials and produces a chapter-level ReportBlueprint.

    This is the orchestrator for the first phase of the ReportAgent pipeline.
    It uses an LLM to understand the requirements, inspect the available test
    artifacts, and design a detailed report structure aligned with IEEE 829.

    The resulting ReportBlueprint is consumed by downstream agents (Searcher,
    Writer, Validator, Assembler) that fill in each section with actual content.

    Usage:
        client = LLMClient(provider="deepseek")
        logger = ReportAgentLogger(run_dir, "experiment_1")
        agent = PlanningAgent(llm_client=client, logger=logger)
        blueprint = agent.plan(
            requirements="Test report for release v2.3",
            material_index=material_index,
            reference_doc="See previous report for format.",
        )
    """

    AGENT_NAME = "PlanningAgent"

    def __init__(
        self,
        llm_client: LLMClient,
        logger: ReportAgentLogger | None = None,
    ) -> None:
        """Initialize the PlanningAgent.

        Args:
            llm_client: Configured LLM client for making API calls.
            logger: Optional structured logger for recording transitions
                    and LLM calls during experiments.
        """
        self._llm = llm_client
        self._logger = logger

    # ── Public API ───────────────────────────────────────────────────────

    def plan(
        self,
        requirements: str,
        material_index: MaterialIndex,
        reference_doc: str | None = None,
    ) -> ReportBlueprint:
        """Analyze all materials and produce a complete ReportBlueprint.

        This method performs the full planning workflow:
        1. Summarizes test materials for the LLM.
        2. Constructs a detailed user prompt.
        3. Calls the LLM to generate a structured blueprint.
        4. Parses and validates the LLM response.
        5. Builds and returns a typed ReportBlueprint.

        Args:
            requirements: The requirements specification text that defines
                          what the report should cover.
            material_index: Normalized test artifact data from all sources.
            reference_doc: Optional reference document (e.g., a prior report,
                           style guide, or template) to guide the structure.

        Returns:
            A complete ReportBlueprint with 10-15 sections, ready for
            consumption by downstream agents.

        Raises:
            RuntimeError: If the LLM call fails or the response cannot
                          be parsed into a valid blueprint.
        """
        self._log_transition(
            from_state=AgentState.INIT,
            to_state=AgentState.PLANNING,
            input_summary=f"Planning report from requirements ({len(requirements)} chars) "
                          f"and {material_index.total_tests} test cases.",
        )

        try:
            # Step 1: Build material summary
            material_summary = _build_material_summary(material_index)

            # Step 2: Construct the user prompt
            user_prompt = _build_user_prompt(
                requirements=requirements,
                material_summary=material_summary,
                reference_doc=reference_doc,
            )

            # Step 3: Call the LLM
            self._log_info(
                f"Calling LLM to generate blueprint from "
                f"{material_index.total_tests} tests, "
                f"{material_index.total_defects} defects, "
                f"{len(material_index.coverage_data)} coverage files."
            )

            llm_response = self._llm.chat(
                system_prompt=_PLANNING_SYSTEM_PROMPT,
                user_prompt=user_prompt,
                agent_name=self.AGENT_NAME,
                purpose="generate_report_blueprint",
                temperature=0.2,
                max_tokens=32768,
                logger=self._logger,
            )

            self._log_info(
                f"LLM response received: {len(llm_response.content)} chars, "
                f"{llm_response.total_tokens} tokens "
                f"({llm_response.input_tokens}+{llm_response.output_tokens}), "
                f"{llm_response.duration_ms:.0f}ms"
            )

            # Step 4: Parse and validate the JSON response
            blueprint_data = _extract_json_from_llm_response(llm_response.content)

            # Step 5: Build the typed blueprint
            blueprint = _parse_blueprint_from_json(blueprint_data)

            self._log_transition(
                from_state=AgentState.PLANNING,
                to_state=AgentState.DONE,
                output_summary=(
                    f"Blueprint created: {blueprint.title} | "
                    f"type={blueprint.report_type.value} | "
                    f"sections={len(blueprint.sections)} | "
                    f"audience={blueprint.audience}"
                ),
            )

            self._log_info(
                f"ReportBlueprint generated successfully with "
                f"{len(blueprint.sections)} sections: "
                f"{', '.join(s.section_id for s in blueprint.sections)}"
            )

            return blueprint

        except Exception as exc:
            self._log_error(exc, "Failed during planning phase")
            self._log_transition(
                from_state=AgentState.PLANNING,
                to_state=AgentState.ERROR,
                output_summary=f"Planning failed: {exc}",
            )
            raise RuntimeError(
                f"PlanningAgent failed to generate ReportBlueprint: {exc}"
            ) from exc

    # ── Helpers ──────────────────────────────────────────────────────────

    def _log_transition(
        self,
        from_state: AgentState,
        to_state: AgentState,
        input_summary: str = "",
        output_summary: str = "",
    ) -> None:
        """Log an agent state transition if a logger is configured."""
        if self._logger is None:
            return
        transition = AgentTransition(
            transition_id="",
            from_agent=self.AGENT_NAME,
            to_agent=self.AGENT_NAME,
            from_state=from_state,
            to_state=to_state,
            input_summary=input_summary,
            output_summary=output_summary,
        )
        self._logger.log_transition(transition)

    def _log_info(self, message: str) -> None:
        """Log an informational message."""
        if self._logger is not None:
            self._logger.logger.info(f"[{self.AGENT_NAME}] {message}")

    def _log_error(self, error: Exception, context: str = "") -> None:
        """Log an error with context."""
        if self._logger is not None:
            self._logger.log_error(self.AGENT_NAME, error, context)


# ── User Prompt Builder ─────────────────────────────────────────────────────────

def _build_user_prompt(
    requirements: str,
    material_summary: str,
    reference_doc: str | None = None,
) -> str:
    """Construct the complete user prompt for the LLM.

    Combines the requirements, material summary, and optional reference
    document into a single structured prompt.

    Args:
        requirements: The requirements specification text.
        material_summary: Pre-built summary of the MaterialIndex.
        reference_doc: Optional reference document content.

    Returns:
        A formatted user prompt string.
    """
    prompt_parts: list[str] = []

    prompt_parts.append("# Report Generation Task")
    prompt_parts.append("")
    prompt_parts.append(
        "Generate a complete, chapter-level ReportBlueprint in JSON format "
        "for a software test report based on the materials below. Follow the "
        "IEEE 829-2008 structure as described in the system prompt."
    )
    prompt_parts.append("")

    # ── Requirements ─────────────────────────────────────────────────────
    prompt_parts.append("## 1. Requirements Specification")
    prompt_parts.append("")
    prompt_parts.append(requirements.strip())
    prompt_parts.append("")

    # ── Material Summary ─────────────────────────────────────────────────
    prompt_parts.append("## 2. Available Test Materials (MaterialIndex)")
    prompt_parts.append("")
    prompt_parts.append(
        "Below is a summary of all available test artifacts. Use this to "
        "determine which sections can be fully supported and which data "
        "mappings are viable."
    )
    prompt_parts.append("")
    prompt_parts.append(material_summary.strip())
    prompt_parts.append("")

    # ── Reference Document ───────────────────────────────────────────────
    if reference_doc:
        prompt_parts.append("## 3. Reference Document")
        prompt_parts.append("")
        prompt_parts.append(
            "The following reference document may provide guidance on "
            "report style, structure, or historical context."
        )
        prompt_parts.append("")
        prompt_parts.append(reference_doc.strip())
        prompt_parts.append("")

    # ── Instructions ─────────────────────────────────────────────────────
    prompt_parts.append("## Instructions")
    prompt_parts.append("")
    prompt_parts.append(
        "1. Determine the report_type based on the materials: "
        "system_test (general), acceptance_test, performance_test, "
        "or integration_test."
    )
    prompt_parts.append(
        "2. Generate 10-15 sections aligned with IEEE 829 TSR structure. "
        "Include only sections for which data is available or can be "
        "reasonably synthesized."
    )
    prompt_parts.append(
        "3. For each section, create specific data_mappings that connect "
        "requirements to MaterialIndex data. Use accurate data_slice paths."
    )
    prompt_parts.append(
        "4. For data-heavy sections, include chart_plans with appropriate "
        "chart types (bar for comparisons, pie for proportions, line for "
        "trends, table for detailed listings, histogram for distributions)."
    )
    prompt_parts.append(
        "5. For each section, provide text_outline entries with distinct "
        "NarrativeRole values (overview, detail, problem_focus, comparison) "
        "that guide the Writer agent's rhetorical structure."
    )
    prompt_parts.append(
        "6. Assign generation_strategy to each section: DATA_DENSE for "
        "metric-heavy sections, NARRATIVE for descriptive sections, "
        "CONCLUSION for synthesis sections, HISTORICAL_UPDATE for comparison "
        "sections."
    )
    prompt_parts.append(
        "7. Return ONLY the JSON object. Do not wrap it in markdown code "
        "fences. Do not include any explanatory text before or after the JSON."
    )
    prompt_parts.append("")

    return "\n".join(prompt_parts)
