"""
ReaderAgent -- evaluates each section's information needs and drives
information gathering during report generation.

The ReaderAgent is responsible for two core tasks:

1.  **Assess information needs** -- Given a section specification, the available
    material index, and any previously generated sections, determine what
    information must be gathered (both from internal test artifacts and external
    knowledge sources) before the section can be written.

2.  **Evaluate sufficiency** -- After the SearcherAgent has retrieved
    information, judge whether the gathered context is sufficient to write
    the section.  If not, produce follow-up information requests to fill the
    remaining gaps.

Both tasks call the LLM for structured reasoning and produce typed outputs
that feed the downstream agents.
"""

from __future__ import annotations

import json
import re
from typing import Any, Optional

from ..utils.types import (
    SectionSpec,
    StructuredContext,
    InformationRequest,
    RetrievedInformation,
    MaterialIndex,
    GeneratedSection,
)
from ..llm.client import LLMClient, LLMResponse
from ..utils.logger import ReportAgentLogger


# ── constants ──────────────────────────────────────────────────────────────────

_SYSTEM_PROMPT_ASSESS = """\
You are the **ReaderAgent**, an expert technical report information analyst
embedded in an automated report-generation pipeline.

## Your context
You receive a *section specification* (title, requirements, data mappings,
chart plans, text outline), a summary of the *available materials* (test case
results, defect reports, performance metrics, coverage data, security/lint
issues), and summaries of *previously generated sections*.

## Your task
Analyse the section and produce a list of **InformationRequest** objects
that describe exactly what information must be gathered before the section
can be written well.

## Guidelines
- **Be thorough** -- every assertion the section must make needs supporting
  data.  If a chart is planned, its data must be queryable.
- **Distinguish internal vs external** -- internal requests are answered from
  the test artifacts (results, logs, coverage reports); external requests
  require web searches or knowledge-base lookups (e.g. industry benchmarks,
  best-practice comparisons, regulatory context).
- **Be specific** -- craft queries that a keyword-based searcher or a web
  search engine can actually resolve.  Prefer concrete terms over vague
  phrases.
- **Consider section complexity** -- a `DATA_DENSE` section needs raw numbers
  and tables; a `NARRATIVE` section needs causal chains and context; a
  `CONCLUSION` section needs high-level summaries and comparisons.
- **Prefer the `structured` format** unless raw text is explicitly needed.

## Output format
Return ONLY a JSON object with a single key `"requests"` whose value is an
array of request objects.  Each request object has these fields:

| Field             | Type     | Description                                      |
|-------------------|----------|--------------------------------------------------|
| request_id        | string   | unique id, e.g. "req_001"                        |
| category          | string   | "internal" or "external"                         |
| query             | string   | precise search query                             |
| context           | string   | why this information is needed for the section   |
| preferred_format  | string   | "structured" / "raw_text" / "tabular"            |
| source_hint       | string\|null | optional hint: "test_cases", "defects", etc. |
| data_category     | string   | WHICH data to search. MUST be one of:        |
|                   |          | "test_execution", "defects", "performance",  |
|                   |          | "coverage", "security", "lint", "raw",       |
|                   |          | "all". Pick the MOST SPECIFIC one -- "all"   |
|                   |          | only when genuinely spans multiple categories.|

Return ONLY valid JSON -- no markdown fences, no commentary."""

_SYSTEM_PROMPT_EVALUATE = """\
You are the **ReaderAgent** quality-assurance module.  Your job is to evaluate
whether the information that has been gathered for a report section is
*sufficient* to write that section at the expected quality level.

## Inputs you receive
1. The **section specification** (title, content requirements, charts, etc.).
2. The original **information requests** that were made.
3. The **retrieved information** for each request (content + relevance score).

## Your task
Judge whether the section can now be written with high quality, and if NOT,
produce a concise list of *follow-up* information requests to fill the gaps.

## Sufficiency criteria
- Every mandatory data point needed by the section's charts and text outline
  is covered by retrieved information with relevance >= 0.5.
- Retrieved information is *specific* enough (e.g. actual numbers, not just
  "there were some failures").
- No critical gap that would force the Writer to hallucinate or leave a
  section incomplete.
- **External data is optional.** If web search returned nothing useful or
  the same query has been tried multiple times, mark sufficient=true.
  The Writer can note "(No external benchmark data available)" — that is
  acceptable. Do NOT loop on unfindable external knowledge.

## Output format
Return ONLY a JSON object:

```json
{
  "is_sufficient": true,
  "assessment_notes": "brief explanation of the decision",
  "follow_up_requests": []
}
```

If `is_sufficient` is false, `follow_up_requests` must contain request
objects in the same format as InformationRequest (with `request_id`,
`category`, `query`, `context`, `preferred_format`, `source_hint`,
`data_category`).

Return ONLY valid JSON -- no markdown fences, no commentary."""


_READER_AGENT_NAME = "ReaderAgent"


class ReaderAgent:
    """Evaluates section information needs and drives information gathering.

    The ReaderAgent sits between the Planner (which produces the
    SectionSpec/blueprint) and the SearcherAgent (which fulfills information
    requests).  It uses the LLM to reason about what data a section needs
    and whether gathered data is sufficient.
    """

    def __init__(
        self,
        llm_client: LLMClient,
        logger: ReportAgentLogger | None = None,
    ) -> None:
        """Create a ReaderAgent.

        Args:
            llm_client: Configured LLM client used for reasoning calls.
            logger: Optional experiment logger for tracing transitions and
                    LLM call records.
        """
        self._llm = llm_client
        self._logger = logger

    # ── public API ──────────────────────────────────────────────────────────────

    def assess_information_needs(
        self,
        section: SectionSpec,
        material_index: MaterialIndex,
        previous_sections: list[GeneratedSection],
    ) -> list[InformationRequest]:
        """Determine what information is required to write *section*.

        Uses the LLM to reason about the section's content requirements,
        data mappings, chart plans, and text outline, cross-referenced with
        the material already available and any previously written sections.

        Args:
            section: The section specification from the report blueprint.
            material_index: Normalised view of all test artifacts.
            previous_sections: Sections that have already been generated
                               (provides narrative context).

        Returns:
            A list of ``InformationRequest`` objects, each tagged as
            ``"internal"`` or ``"external"``.
        """
        self._log("assess_information_needs", section.section_id,
                  f"Assessing needs for '{section.title}' "
                  f"(strategy={section.generation_strategy.value})")

        try:
            user_prompt = self._build_assess_prompt(
                section, material_index, previous_sections
            )
            response = self._call_llm(
                system_prompt=_SYSTEM_PROMPT_ASSESS,
                user_prompt=user_prompt,
                purpose="assess_information_needs",
            )
            requests = self._parse_requests(response.content, section.section_id)
            self._log("assess_information_needs", section.section_id,
                      f"Identified {len(requests)} information requests "
                      f"(internal={sum(1 for r in requests if r.category == 'internal')}, "
                      f"external={sum(1 for r in requests if r.category == 'external')})")
            return requests

        except Exception as exc:
            self._log_error("assess_information_needs", section.section_id, exc)
            # Return a safe fallback: a single internal request for the raw
            # requirements so the pipeline does not deadlock.
            return [
                InformationRequest(
                    request_id=f"{section.section_id}_fallback_001",
                    category="internal",
                    query=section.content_requirements or section.title,
                    context=f"Fallback request after error: {exc}",
                    preferred_format="structured",
                )
            ]

    def evaluate_sufficiency(
        self,
        section: SectionSpec,
        requests: list[InformationRequest],
        retrieved: list[RetrievedInformation],
    ) -> tuple[bool, list[InformationRequest]]:
        """Check whether the gathered context is sufficient for writing.

        Maps each original request to its retrieved information, then asks
        the LLM to judge sufficiency.  When the LLM call fails, falls back to
        a heuristic based on relevance scores.

        Args:
            section: The section that will be written.
            requests: The original information requests sent to the searcher.
            retrieved: The information returned by the searcher.

        Returns:
            A ``(is_sufficient, follow_up_requests)`` tuple.  When
            ``is_sufficient`` is ``True`` the writer may proceed; otherwise
            ``follow_up_requests`` should be dispatched to the searcher.
        """
        self._log("evaluate_sufficiency", section.section_id,
                  f"Evaluating {len(retrieved)} retrieved items "
                  f"against {len(requests)} original requests")

        try:
            user_prompt = self._build_evaluate_prompt(
                section, requests, retrieved
            )
            response = self._call_llm(
                system_prompt=_SYSTEM_PROMPT_EVALUATE,
                user_prompt=user_prompt,
                purpose="evaluate_sufficiency",
            )
            result = self._parse_sufficiency(response.content, section.section_id)

            self._log("evaluate_sufficiency", section.section_id,
                      f"Sufficiency: {result[0]}, "
                      f"follow-ups: {len(result[1])}")
            return result

        except Exception as exc:
            self._log_error("evaluate_sufficiency", section.section_id, exc)
            # Heuristic fallback
            return self._heuristic_sufficiency(requests, retrieved, section)

    # ── prompt builders ────────────────────────────────────────────────────────

    def _build_assess_prompt(
        self,
        section: SectionSpec,
        material_index: MaterialIndex,
        previous_sections: list[GeneratedSection],
    ) -> str:
        """Construct the user prompt for ``assess_information_needs``."""
        parts: list[str] = []

        # --- section specification ---
        parts.append("=== SECTION SPECIFICATION ===")
        parts.append(f"Section ID:    {section.section_id}")
        parts.append(f"Title:         {section.title}")
        parts.append(f"Number:        {section.section_number}")
        parts.append(f"Priority:      {section.priority.value}")
        parts.append(f"Strategy:      {section.generation_strategy.value}")
        parts.append("")

        if section.content_requirements:
            parts.append("Content Requirements:")
            parts.append(section.content_requirements)
            parts.append("")

        # data mappings
        if section.data_mappings:
            parts.append("Data Mappings:")
            for dm in section.data_mappings:
                parts.append(
                    f"  - {dm.requirement} -> {dm.data_slice} "
                    f"(confidence={dm.confidence:.0%}, found={dm.found})"
                )
                if dm.description:
                    parts.append(f"    {dm.description}")
            parts.append("")

        # chart plans
        if section.chart_plans:
            parts.append("Chart Plans:")
            for cp in section.chart_plans:
                parts.append(
                    f"  - {cp.chart_type}: {cp.title}"
                )
                if cp.data_references:
                    parts.append(f"    data refs: {', '.join(cp.data_references)}")
                if cp.columns:
                    parts.append(f"    columns:   {', '.join(cp.columns)}")
            parts.append("")

        # text outline
        if section.text_outline:
            parts.append("Text Outline (narrative blocks):")
            for to in section.text_outline:
                parts.append(f"  - [{to.role.value}] {'; '.join(to.key_points)}")
                if to.data_dependencies:
                    parts.append(f"    depends on: {', '.join(to.data_dependencies)}")
            parts.append("")

        # cross references
        if section.cross_references:
            parts.append("Cross References Needed:")
            for cr in section.cross_references:
                parts.append(f"  - {cr}")
            parts.append("")

        # formatting constraints
        if section.formatting_constraints:
            parts.append("Formatting Constraints:")
            for k, v in section.formatting_constraints.items():
                parts.append(f"  - {k}: {v}")
            parts.append("")

        # --- available materials ---
        parts.append("=== AVAILABLE MATERIALS ===")
        parts.append(self._summarise_material_index(material_index))

        # --- previous sections ---
        if previous_sections:
            parts.append("=== PREVIOUSLY GENERATED SECTIONS ===")
            for ps in previous_sections:
                parts.append(
                    f"[{ps.section_id}] {ps.title} "
                    f"(strategy={ps.strategy.value}, iter={ps.iteration})"
                )
                # Include a brief excerpt (first 300 chars)
                excerpt = ps.content[:300].replace("\n", " ")
                parts.append(f"  Excerpt: {excerpt}...")
            parts.append("")

        # --- instructions ---
        parts.append("=== INSTRUCTIONS ===")
        parts.append(
            "Analyse the section specification above and produce a JSON "
            "array of InformationRequest objects.  For each data mapping, "
            "chart plan entry, and text-outline key-point consider what "
            "specific information is required.  Distinguish between "
            "information obtainable from the available materials (internal) "
            "and information that requires external lookup (external)."
        )
        parts.append("")
        parts.append("Return ONLY the JSON object with the 'requests' key.")

        return "\n".join(parts)

    def _build_evaluate_prompt(
        self,
        section: SectionSpec,
        requests: list[InformationRequest],
        retrieved: list[RetrievedInformation],
    ) -> str:
        """Construct the user prompt for ``evaluate_sufficiency``."""
        parts: list[str] = []

        # --- section ---
        parts.append("=== SECTION ===")
        parts.append(f"ID: {section.section_id}  Title: {section.title}")
        parts.append(f"Strategy: {section.generation_strategy.value}")
        if section.content_requirements:
            parts.append(f"Requirements: {section.content_requirements[:500]}")
        parts.append("")

        # --- original requests ---
        parts.append("=== ORIGINAL INFORMATION REQUESTS ===")
        for r in requests:
            parts.append(f"  [{r.request_id}] ({r.category}) {r.query}")
            parts.append(f"    Context: {r.context}")
            if r.source_hint:
                parts.append(f"    Hint: {r.source_hint}")
        parts.append("")

        # --- retrieved information ---
        parts.append("=== RETRIEVED INFORMATION ===")
        # Group by request_id
        by_request: dict[str, list[RetrievedInformation]] = {}
        for ri in retrieved:
            by_request.setdefault(ri.request_id, []).append(ri)

        for req_id, items in by_request.items():
            parts.append(f"  Request: {req_id} ({len(items)} result(s))")
            for item in items:
                parts.append(
                    f"    source={item.source} "
                    f"relevance={item.relevance_score:.2f} "
                    f"found={item.found}"
                )
                # Truncate long content
                content_preview = item.content[:400].replace("\n", " ")
                parts.append(f"    content: {content_preview}...")
        parts.append("")

        # --- unmatched requests ---
        matched_ids = {ri.request_id for ri in retrieved}
        unmatched = [r for r in requests if r.request_id not in matched_ids]
        if unmatched:
            parts.append("=== UNMATCHED REQUESTS (no results returned) ===")
            for r in unmatched:
                parts.append(f"  [{r.request_id}] {r.query}")
            parts.append("")

        # --- instructions ---
        parts.append("=== INSTRUCTIONS ===")
        parts.append(
            "Evaluate whether the retrieved information is sufficient to "
            "write this section.  Consider:\n"
            "1. Are all required data points covered?\n"
            "2. Is the information specific enough (numbers, names, counts)?\n"
            "3. Would the Writer agent be forced to invent or skip content?\n\n"
            "Return ONLY a JSON object with keys: is_sufficient (bool), "
            "assessment_notes (string), follow_up_requests (array)."
        )

        return "\n".join(parts)

    # ── LLM helpers ────────────────────────────────────────────────────────────

    def _call_llm(
        self,
        system_prompt: str,
        user_prompt: str,
        purpose: str,
        temperature: float = 0.3,
        max_tokens: int = 16384,
    ) -> LLMResponse:
        """Wrap ``llm_client.chat`` with the ReaderAgent name and logging."""
        return self._llm.chat(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            agent_name=_READER_AGENT_NAME,
            purpose=purpose,
            temperature=temperature,
            max_tokens=max_tokens,
            logger=self._logger,
        )

    # ── JSON parsing ───────────────────────────────────────────────────────────

    @staticmethod
    def _extract_json(text: str) -> dict | list:
        """Extract a JSON object/array from an LLM response.

        Handles markdown code fences, leading/trailing commentary, and
        other common formatting quirks.

        Raises ``ValueError`` if no valid JSON can be extracted.
        """
        # 1. Try raw parse
        text = text.strip()
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            pass

        # 2. Try extracting from ```json ... ``` fences
        fence_pattern = re.compile(
            r"```(?:json)?\s*\n?(.*?)\n?```", re.DOTALL | re.IGNORECASE
        )
        matches = fence_pattern.findall(text)
        for match in matches:
            try:
                return json.loads(match.strip())
            except json.JSONDecodeError:
                continue

        # 3. Try finding the first balanced { } or [ ] block
        for start_char, end_char in (("{", "}"), ("[", "]")):
            start = text.find(start_char)
            if start == -1:
                continue
            depth = 0
            for i, ch in enumerate(text[start:], start=start):
                if ch == start_char:
                    depth += 1
                elif ch == end_char:
                    depth -= 1
                    if depth == 0:
                        try:
                            return json.loads(text[start : i + 1])
                        except json.JSONDecodeError:
                            break
                elif depth == 0:
                    break

        raise ValueError(f"Could not extract valid JSON from LLM response:\n{text[:500]}")

    def _parse_requests(
        self, raw: str, section_id: str
    ) -> list[InformationRequest]:
        """Parse LLM output into a list of ``InformationRequest`` objects."""
        data = self._extract_json(raw)

        # The LLM may return the array directly or wrapped in an object
        if isinstance(data, list):
            raw_requests = data
        elif isinstance(data, dict):
            raw_requests = data.get("requests", [])
        else:
            raise ValueError(f"Unexpected JSON type: {type(data)}")

        requests: list[InformationRequest] = []
        for i, item in enumerate(raw_requests):
            try:
                req = InformationRequest(
                    request_id=item.get("request_id", f"{section_id}_req_{i:03d}"),
                    category=item.get("category", "internal"),
                    query=item.get("query", ""),
                    context=item.get("context", ""),
                    preferred_format=item.get("preferred_format", "structured"),
                    source_hint=item.get("source_hint"),
                    data_category=item.get("data_category", "all"),
                )
                requests.append(req)
            except Exception as exc:
                self._log(
                    "_parse_requests", section_id,
                    f"Skipping malformed request at index {i}: {exc}"
                )
                continue

        return requests

    def _parse_sufficiency(
        self, raw: str, section_id: str
    ) -> tuple[bool, list[InformationRequest]]:
        """Parse LLM output into a sufficiency decision."""
        data = self._extract_json(raw)

        if not isinstance(data, dict):
            raise ValueError(f"Expected JSON object, got {type(data)}")

        is_sufficient = bool(data.get("is_sufficient", False))
        assessment_notes = data.get("assessment_notes", "")

        follow_up_raw = data.get("follow_up_requests", [])
        follow_ups: list[InformationRequest] = []
        for i, item in enumerate(follow_up_raw):
            try:
                req = InformationRequest(
                    request_id=item.get(
                        "request_id", f"{section_id}_followup_{i:03d}"
                    ),
                    category=item.get("category", "internal"),
                    query=item.get("query", ""),
                    context=item.get("context", assessment_notes),
                    preferred_format=item.get("preferred_format", "structured"),
                    source_hint=item.get("source_hint"),
                    data_category=item.get("data_category", "all"),
                )
                follow_ups.append(req)
            except Exception as exc:
                self._log(
                    "_parse_sufficiency", section_id,
                    f"Skipping malformed follow-up at index {i}: {exc}"
                )
                continue

        return is_sufficient, follow_ups

    # ── heuristic fallback ─────────────────────────────────────────────────────

    @staticmethod
    def _heuristic_sufficiency(
        requests: list[InformationRequest],
        retrieved: list[RetrievedInformation],
        section: SectionSpec,
    ) -> tuple[bool, list[InformationRequest]]:
        """Fallback sufficiency check when the LLM call fails.

        Strategy: if every request has at least one retrieved item with
        relevance >= 0.5, treat as sufficient.  Otherwise generate follow-up
        requests for the unsatisfied ones.
        """
        if not requests:
            return True, []

        # Group retrieved by request_id
        retrieved_by_req: dict[str, list[RetrievedInformation]] = {}
        for ri in retrieved:
            retrieved_by_req.setdefault(ri.request_id, []).append(ri)

        follow_ups: list[InformationRequest] = []
        for req in requests:
            matches = retrieved_by_req.get(req.request_id, [])
            best_score = max(
                (m.relevance_score for m in matches), default=0.0
            )
            if best_score < 0.5:
                follow_ups.append(
                    InformationRequest(
                        request_id=f"{section.section_id}_followup_heuristic_{len(follow_ups):03d}",
                        category=req.category,
                        query=f"[REFINED] {req.query}",
                        context=f"Insufficient match (best score={best_score:.2f}). Original context: {req.context}",
                        preferred_format=req.preferred_format,
                        source_hint=req.source_hint,
                    )
                )

        is_sufficient = len(follow_ups) == 0
        return is_sufficient, follow_ups

    # ── material summary helper ────────────────────────────────────────────────

    @staticmethod
    def _summarise_material_index(mi: MaterialIndex) -> str:
        """Produce a concise, human-readable summary of *mi* for the LLM."""
        lines: list[str] = []

        # Test cases
        lines.append(f"Test Cases: {mi.total_tests} total")
        statuses = mi.get_tests_by_status()
        lines.append(f"  Status breakdown: {json.dumps(statuses)}")
        lines.append(f"  Pass rate: {mi.pass_rate:.1%}")
        # List unique components
        components = sorted({tc.component for tc in mi.test_cases if tc.component})
        if components:
            lines.append(f"  Components: {', '.join(components[:15])}")

        # Defects
        lines.append(f"Defects: {mi.total_defects} total")
        sevs = mi.get_defects_by_severity()
        if sevs:
            lines.append(f"  Severity: {json.dumps(sevs)}")
        dcomponents = mi.get_defects_by_component()
        if dcomponents:
            lines.append(f"  By component: {json.dumps(dcomponents)}")
        # Sample a few defect titles
        if mi.defects:
            sample_titles = [d.title[:60] for d in mi.defects[:5]]
            lines.append(f"  Sample titles: {'; '.join(sample_titles)}")

        # Performance
        if mi.performance_metrics:
            lines.append(f"Performance Metrics: {len(mi.performance_metrics)} endpoints")
            for pm in mi.performance_metrics[:5]:
                lines.append(
                    f"  {pm.method} {pm.endpoint}: "
                    f"med={pm.median_ms:.1f}ms p95={pm.p95_ms:.1f}ms "
                    f"rps={pm.throughput_rps:.1f}"
                )

        # Coverage
        if mi.coverage_data:
            lines.append(f"Coverage Data: {len(mi.coverage_data)} files")
            lines.append(f"  Overall coverage: {mi.overall_coverage:.1%}")
            for cd in mi.coverage_data[:5]:
                lines.append(
                    f"  {cd.file_path}: {cd.percent_covered:.1f}% "
                    f"({cd.lines_covered}/{cd.lines_total} lines)"
                )

        # Security
        if mi.security_issues:
            lines.append(f"Security Issues: {len(mi.security_issues)}")
            for si in mi.security_issues[:5]:
                lines.append(f"  [{si.severity}] {si.title} ({si.file_path})")

        # Lint
        if mi.lint_issues:
            lines.append(f"Lint Issues: {len(mi.lint_issues)}")
            linters = sorted({li.linter for li in mi.lint_issues})
            lines.append(f"  Linters: {', '.join(linters)}")

        # Execution summary
        if mi.execution_summary:
            lines.append(
                f"Execution Summary: {json.dumps(mi.execution_summary, default=str)[:300]}"
            )

        # Raw artifacts inventory
        if mi.raw_artifacts:
            artifact_names = list(mi.raw_artifacts.keys())
            lines.append(f"Raw Artifacts Available: {', '.join(artifact_names[:10])}")

        return "\n".join(lines)

    # ── Validator Feedback Analysis ──────────────────────────────────────

    def analyze_validator_feedback(
        self,
        section_spec,
        validation,
        context: "StructuredContext",
        previous_sections: list,
    ) -> list:
        """
        Analyze Validator rejection feedback and formulate new information requests.

        Called when the Validator rejects a section due to data/accuracy issues
        (L2), logical inconsistencies (L3), or cross-section coherence problems (L4).
        The Reader analyzes WHAT information is missing and formulates targeted
        requests for the Searcher.

        Args:
            section_spec: The section that was rejected.
            validation: ValidationReport with issues.
            context: Current StructuredContext for the section.
            previous_sections: Previously approved sections.

        Returns:
            List of InformationRequest for the Searcher.
        """
        from ..utils.types import InformationRequest

        section_id = section_spec.section_id

        # Extract the specific data categories that have issues
        needed_categories: set[str] = set()
        issue_summaries: list[str] = []

        for issue in validation.issues:
            issue_summaries.append(
                f"[{issue.severity.value}][{issue.layer.value}] {issue.description}"
            )
            # Map issue layer to likely data need
            if issue.layer.value == "data_accuracy":
                # Numerical accuracy issues → need raw test data to verify
                desc_lower = issue.description.lower()
                if "test" in desc_lower or "pass" in desc_lower:
                    needed_categories.add("test_execution")
                if "defect" in desc_lower or "bug" in desc_lower:
                    needed_categories.add("defects")
                if "performance" in desc_lower or "response" in desc_lower:
                    needed_categories.add("performance")
                if "coverage" in desc_lower:
                    needed_categories.add("coverage")
                if "security" in desc_lower or "vulnerability" in desc_lower:
                    needed_categories.add("security")
            elif issue.layer.value == "logic":
                # Logic issues → may need all relevant data to resolve contradictions
                needed_categories.add("test_execution")
                needed_categories.add("defects")
            elif issue.layer.value == "coherence":
                # Cross-section issues → need data from other sections + current
                needed_categories.add("test_execution")
                needed_categories.add("defects")

        # If no specific categories identified, request all
        if not needed_categories:
            needed_categories.add("all")

        # Build targeted requests
        requests = []
        for j, cat in enumerate(sorted(needed_categories)):
            from ..agents.searcher_agent import DATA_CATEGORY_REGISTRY
            cat_info = DATA_CATEGORY_REGISTRY.get(cat, {})
            label = cat_info.get("label", cat)

            requests.append(InformationRequest(
                request_id=f"fix_{section_id}_{j}",
                category="internal",
                query=f"Retrieve ALL {label} data to address validator feedback",
                context=f"Validator rejected section '{section_id}'. Issues: {'; '.join(issue_summaries[:5])}",
                data_category=cat,
            ))

        self._log("analyze_feedback", section_id,
                  f"Validator issues: {len(validation.issues)} → "
                  f"{len(requests)} requests for categories: {sorted(needed_categories)}")

        return requests

    # ── logging helpers ────────────────────────────────────────────────────────

    def _log(self, method: str, section_id: str, message: str) -> None:
        if self._logger is not None:
            self._logger.logger.info(
                f"[ReaderAgent.{method}] section={section_id} | {message}"
            )

    def _log_error(
        self, method: str, section_id: str, exc: Exception
    ) -> None:
        if self._logger is not None:
            self._logger.log_error(
                _READER_AGENT_NAME, exc,
                context=f"{method} section={section_id}"
            )
