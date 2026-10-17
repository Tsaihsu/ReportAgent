"""
WriterAgent — generates section content from plan and structured context.

Key design:
- Prompt assembly: static content FIRST (system prompt, IEEE 829 ref, previous
  sections) → cache hit; dynamic content LAST (current section plan, context data)
  → forces model attention on what changed.
- Strategy-aware generation: DATA_DENSE, NARRATIVE, CONCLUSION, HISTORICAL_UPDATE.
- Data gaps handled explicitly: "(Data not available in provided test artifacts)".
"""

from __future__ import annotations

import json

from ..utils.types import (
    GeneratedSection, GenerationStrategy, SectionSpec,
    StructuredContext, NarrativeRole, MaterialIndex,
)
from ..llm.client import LLMClient
from ..llm.tools import WRITER_TOOLS, DataTools
from ..llm.chart_tools import CHART_TOOLS, ChartTools
from ..utils.logger import ReportAgentLogger


# ── Static System Prompts (always cached) ──────────────────────────────────

IEEE_829_SYSTEM_PROMPT = """You are a Senior Test Report Writer at an IEEE 829-compliant software testing organization. Your role is to produce clear, precise, and standards-conforming test report sections.

## Your Identity
- You are an experienced test engineer who understands software testing methodologies.
- You write for a professional audience of engineers, QA leads, and project managers.
- Your writing style is factual, concise, and well-structured.

## CRITICAL: ReAct Output Discipline (Think → Act → Observe → Write)
- You have access to **data tools**: calculate(), count_by_field(), sum_field()
  and **chart tools**: pie_chart(), bar_chart(), line_chart().
- **ReAct workflow**:
  1. **THINK** (internal): what numbers and charts does this section need?
  2. **ACT**: call data tools to get exact numbers, then call chart tools to
     generate proper PNG images for any visual data.
  3. **OBSERVE**: read the tool results carefully — chart tools return a
     file_path; embed it as `![title](file_path)` in your Markdown.
  4. **WRITE**: produce the complete section in Markdown.
- **THE WRITE PHASE IS MANDATORY.** After your final tool call, you MUST write
  the complete section content. A section with only tool calls and no prose is
  a FAILED section.
- **NEVER output tool call syntax in your final response.** The `<invoke>` or
  `<function_call>` tags are for internal use only. Your final output must be
  pure Markdown — headings, tables, paragraphs, lists.
- **NEVER draw ASCII charts.** Use pie_chart(), bar_chart(), or line_chart()
  to generate proper PNG images instead. ASCII art like `██` is unprofessional
  in an IEEE 829 report.
- NEVER do arithmetic in your head. You are bad at math. ALWAYS call tools.
- Numbers in the context may be WRONG. Verify EVERY percentage and total
  by calling tools on the raw counts.
- For overall metrics (total coverage, overall pass rate): use sum_field()
  to get totals, then calculate() to compute the percentage.
- If the context doesn't have raw numbers, write "(Data not available
  in provided test artifacts)" — do NOT fabricate.

## IEEE 829-2008 Requirements
- Tables MUST have descriptive captions above them.
- Section numbering MUST follow hierarchical decimal format (e.g., 5.2.1).
- Use consistent terminology throughout.

## Output Format
- Write in Markdown.
- Use tables for structured data (defect lists, performance metrics, coverage breakdowns).
- Use bullet lists for qualitative findings.
- Return ONLY the section content. No meta-commentary, no preambles.
"""

STRATEGY_PROMPTS = {
    GenerationStrategy.DATA_DENSE: """
## DATA_DENSE Strategy
- Present numerical findings first (key metrics), then detailed breakdown.
- Include tables for defect distributions, test execution stats, performance data.
- Contextualize numbers: compare to baselines, identify outliers, note trends.
- Every table cell with a number must reference its data source.
""",
    GenerationStrategy.NARRATIVE: """
## NARRATIVE Strategy
- Write clear expository prose describing the test environment, methodology, or configuration.
- Be specific: use concrete version numbers, hardware specs, configuration parameters.
- Avoid generic filler. Every sentence should convey specific information.
""",
    GenerationStrategy.CONCLUSION: """
## CONCLUSION Strategy
- Synthesize findings from all previous sections into an integrated judgment.
- Every qualitative claim (e.g., "acceptable reliability") MUST cite specific quantitative evidence.
- Include: overall assessment, key risks, and a clear release recommendation.
- Format recommendation: APPROVED / CONDITIONALLY APPROVED / REJECTED with rationale.
""",
    GenerationStrategy.HISTORICAL_UPDATE: """
## HISTORICAL_UPDATE Strategy
- Compare current results against the historical baseline.
- Highlight changes: [NEW], [IMPROVED], [REGRESSED], [UNCHANGED].
- Include a change summary table.
""",
}

REVISION_SYSTEM_PROMPT = """You are a Senior Test Report Editor. Your task is to revise a test report section based on structured validator feedback.

## ReAct Workflow for Revision
1. **THINK**: what issues need fixing? Which numbers need re-verification?
2. **ACT**: call calculate(), count_by_field(), sum_field() to get correct values.
3. **OBSERVE**: read the tool results — these ARE the correct numbers.
4. **WRITE**: produce the complete revised section in pure Markdown.

## Rules
1. Address EVERY issue listed in the feedback.
2. Keep all correctly-written content intact — only change what the feedback identifies.
3. If the feedback says data is missing, add "(Data not available in provided test artifacts)" at the relevant location.
4. If the feedback says a number is wrong, use the tools to recompute the correct value.
5. **THE WRITE PHASE IS MANDATORY.** After your final tool call, you MUST produce the complete revised section. DO NOT stop after tool calls — write the actual content.
6. **NEVER output tool call syntax in your final response.** Tool calls are internal. Your output must be pure Markdown.
7. Return the COMPLETE revised section in Markdown. Do not include meta-commentary.
"""


class WriterAgent:
    """Generates and revises test report section content."""

    AGENT_NAME = "WriterAgent"

    def __init__(self, llm_client: LLMClient, logger: ReportAgentLogger | None = None,
                 material_index: MaterialIndex | None = None,
                 chart_tools: ChartTools | None = None):
        self._llm = llm_client
        self._logger = logger
        self._data_tools = DataTools(material_index) if material_index else None
        self._chart_tools = chart_tools
        # Combine tool defs and executor — both data and chart tools
        if material_index:
            self._tool_defs = WRITER_TOOLS + (CHART_TOOLS if chart_tools else [])
        else:
            self._tool_defs = []
        # Composite tool executor: dispatches to either DataTools or ChartTools
        self._tool_executor = _CompositeExecutor(self._data_tools, self._chart_tools) if material_index else None

    # ── Generation ────────────────────────────────────────────────────────

    def write_section(
        self,
        section: SectionSpec,
        context: StructuredContext,
        previous_sections: list[GeneratedSection],
    ) -> GeneratedSection:
        """Generate a new section from the plan and context."""
        strategy = section.generation_strategy
        system_prompt = self._build_system_prompt(strategy)
        user_prompt = self._build_user_prompt(section, context, previous_sections, strategy)

        self._log("writing", f"section '{section.section_id}' with strategy {strategy.value}")

        # All sections use ReAct function calling when tools are available.
        # Not limited to DATA_DENSE — even NARRATIVE/CONCLUSION sections
        # may need to verify numbers from the context.
        if self._tool_executor is not None:
            response = self._llm.chat(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                tools=self._tool_defs,
                tool_executor=self._tool_executor,
                agent_name=self.AGENT_NAME,
                purpose=f"section_generation_{section.section_id}",
                temperature=0.3,
                max_tokens=65536,
                max_tool_rounds=10,
                logger=self._logger,
            )
        else:
            response = self._llm.chat(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                agent_name=self.AGENT_NAME,
                purpose=f"section_generation_{section.section_id}",
                temperature=0.3,
                max_tokens=65536,
                logger=self._logger,
            )

        return GeneratedSection(
            section_id=section.section_id,
            title=section.title,
            content=response.content,
            strategy=strategy,
            iteration=0,
        )

    # ── Revision ──────────────────────────────────────────────────────────

    def revise_current_section(
        self,
        section: GeneratedSection,
        feedback: str,
        context: StructuredContext,
        previous_sections: list[GeneratedSection],
    ) -> GeneratedSection:
        """Revise the current section based on validator feedback.

        Only the CURRENT section is revised. Previous approved sections
        are included as static prefix (for cache optimization) but NOT modified.
        """
        iteration = section.iteration + 1
        self._log("revising", f"section '{section.section_id}' (iteration {iteration})")

        system_prompt = REVISION_SYSTEM_PROMPT
        user_prompt = self._build_revision_prompt(
            section, feedback, context, previous_sections
        )

        # Use ReAct function calling when tools are available
        if self._tool_executor is not None:
            response = self._llm.chat(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                tools=self._tool_defs,
                tool_executor=self._tool_executor,
                agent_name=self.AGENT_NAME,
                purpose=f"section_revision_{section.section_id}",
                temperature=0.3,
                max_tokens=65536,
                max_tool_rounds=10,
                logger=self._logger,
            )
        else:
            response = self._llm.chat(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                agent_name=self.AGENT_NAME,
                purpose=f"section_revision_{section.section_id}",
                temperature=0.3,
                max_tokens=65536,
                logger=self._logger,
            )

        return GeneratedSection(
            section_id=section.section_id,
            title=section.title,
            content=response.content,
            strategy=section.strategy,
            iteration=iteration,
            metadata=section.metadata,
        )

    # ── Prompt Assembly (cache-optimized) ─────────────────────────────────

    def _build_system_prompt(self, strategy: GenerationStrategy) -> str:
        """Static system prompt (always cached)."""
        parts = [IEEE_829_SYSTEM_PROMPT]
        extra = STRATEGY_PROMPTS.get(strategy, "")
        if extra:
            parts.append(extra)
        return "\n".join(parts)

    def _build_user_prompt(
        self,
        section: SectionSpec,
        context: StructuredContext,
        previous_sections: list[GeneratedSection],
        strategy: GenerationStrategy,
    ) -> str:
        """
        Prompt assembly order (cache-optimized):
          1. [STATIC] IEEE 829 base reference
          2. [STATIC for this section] Previously approved sections
          --- CACHE BOUNDARY ---
          3. [DYNAMIC] Current section plan
          4. [DYNAMIC] Context data summary
          5. [DYNAMIC] Reference data tables (DATA_DENSE only)
        """
        parts: list[str] = []

        # ── Part 1-2: Static / cacheable prefix ──
        # Part 1: No section-specific preamble (strategy is in system prompt)

        # Part 2: Previous sections (same for all calls within this section)
        # Cap total previous-section content at ~40K chars to avoid
        # starving later sections of output budget.
        if previous_sections:
            parts.append("## Previously Approved Sections\n")
            _MAX_PREV_CHARS = 40000
            _per_section = max(1500, _MAX_PREV_CHARS // max(len(previous_sections), 1))
            for prev in previous_sections:
                parts.append(
                    f"### {prev.title}\n\n{prev.content[:_per_section]}\n"
                )
                parts.append("---\n")

        # ── Part 3-5: Dynamic / varying content ──

        # Part 3: Current section plan
        parts.append(self._format_section_plan(section, strategy))

        # Part 4: Context data summary (compact)
        parts.append(self._format_context(context))

        # Part 5: Reference data (data tables, only for DATA_DENSE)
        if strategy == GenerationStrategy.DATA_DENSE:
            data_table = self._format_data_tables(context)
            if data_table:
                parts.append("## Reference Data\n")
                parts.append(data_table)

        parts.append(
            "\n\n## FINAL INSTRUCTION\n"
            "After you have called tools and observed the results, write the "
            "COMPLETE section content in pure Markdown. Your final message must "
            "contain ONLY the section content — no tool call syntax, no "
            "meta-commentary, no internal monologue. Start directly with the "
            "section heading (###) and proceed through all content.\n\n"
            "This is the ONLY output you should produce after your tool calls "
            "are complete."
        )
        return "\n\n".join(parts)

    def _build_revision_prompt(
        self,
        section: GeneratedSection,
        feedback: str,
        context: StructuredContext,
        previous_sections: list[GeneratedSection],
    ) -> str:
        """
        Revision prompt assembly:
          1. [STATIC] Previous approved sections
          --- CACHE BOUNDARY ---
          2. [DYNAMIC] Current section content (needs revision)
          3. [DYNAMIC] Validator feedback
          4. [DYNAMIC] Updated context data (if new data was retrieved)
        """
        parts: list[str] = []

        # Part 1: Static prefix (previous sections)
        if previous_sections:
            parts.append("## Previously Approved Sections (read-only reference)\n")
            _MAX_PREV_CHARS = 40000
            _per = max(1500, _MAX_PREV_CHARS // max(len(previous_sections), 1))
            for prev in previous_sections:
                parts.append(f"### {prev.title}\n\n{prev.content[:_per]}\n---\n")

        # Part 2: Current section (to be revised)
        parts.append(f"## Current Section Content (TO REVISE)\n\n{section.content}\n")

        # Part 3: Feedback
        parts.append(feedback)

        # Part 4: Context data (compact summary only — full data was provided in initial generation)
        if context.data_summaries:
            parts.append(
                f"\n## Context Data Summary\n"
                f"{json.dumps(context.data_summaries, indent=2, default=str)}"
            )

        parts.append(
            "\n\n---\n"
            "Revise the section now. Address every issue in the feedback. "
            "Return the COMPLETE revised section in Markdown. No meta-commentary."
        )
        return "\n\n".join(parts)

    # ── Formatters ────────────────────────────────────────────────────────

    @staticmethod
    def _format_section_plan(section: SectionSpec, strategy: GenerationStrategy) -> str:
        lines = [
            f"## Section Plan\n",
            f"Number: {section.section_number}",
            f"Title: {section.title}",
            f"ID: {section.section_id}",
            f"Strategy: {strategy.value}",
            f"Priority: {section.priority.value}",
        ]
        if section.content_requirements:
            lines.append(f"\n### Content Requirements\n{section.content_requirements}")
        if section.text_outline:
            lines.append("\n### Outline")
            for i, o in enumerate(section.text_outline, 1):
                kps = "; ".join(o.key_points) if o.key_points else "(none)"
                lines.append(f"  {i}. [{o.role.value}] {kps}")
        return "\n".join(lines)

    @staticmethod
    def _format_context(context: StructuredContext) -> str:
        """Format context as compact summary (NOT full entity dump)."""
        lines = ["## Context Data\n"]
        summaries = context.data_summaries
        if summaries:
            lines.append(f"Items available: {summaries.get('total_items', 0)}")
            lines.append(f"Items found: {summaries.get('found_items', 0)}")
            lines.append(f"Categories: {summaries.get('categories_covered', [])}")

        # Include gaps if any
        if context.remaining_gaps:
            lines.append(f"\n### Data Gaps ({len(context.remaining_gaps)} items)")
            for gap in context.remaining_gaps[:5]:
                lines.append(f"  - {gap[:150]}")

        # Include a short summary of internal data
        internal_count = len(context.internal_data)
        if internal_count > 0:
            lines.append(f"\nInternal data blocks: {internal_count}")
            # Show first 200 chars of each block (category header)
            for info in context.internal_data[:10]:
                preview = info.content[:200].replace("\n", " ")
                source_name = info.source
                lines.append(f"  [{source_name}] {preview}...")

        return "\n".join(lines)

    @staticmethod
    def _format_data_tables(context: StructuredContext) -> str:
        """
        Format structured data as reference tables for DATA_DENSE sections.

        Only includes data blocks that contain structured entity information
        (test cases, defects, performance metrics), not raw text.
        """
        lines: list[str] = []
        for info in context.internal_data:
            if not info.found:
                continue
            cat = info.metadata.get("category", "") if hasattr(info, 'metadata') else ""
            if cat in ("test_execution", "defects", "performance", "coverage", "security"):
                # Include the content (which is a formatted entity list)
                content = info.content
                if len(content) > 5000:
                    content = content[:20000] + "\n[... truncated for brevity ...]"
                lines.append(content)
                lines.append("")
        return "\n".join(lines) if lines else ""

    # ── Helpers ────────────────────────────────────────────────────────────

    def _log(self, action: str, detail: str):
        if self._logger:
            self._logger.logger.info(
                f"{self.AGENT_NAME}: {action} {detail}"
            )


# ── Composite Tool Executor ───────────────────────────────────────────────

class _CompositeExecutor:
    """Dispatches tool calls to multiple executors (DataTools + ChartTools)."""

    def __init__(self, data_tools, chart_tools):
        self._data = data_tools
        self._chart = chart_tools

    def call(self, function_name: str, arguments: dict) -> str:
        import json
        # Try data tools first; fall through to chart tools on error
        if self._data:
            result = self._data.call(function_name, arguments)
            try:
                if "error" not in json.loads(result):
                    return result
            except json.JSONDecodeError:
                return result
        # Try chart tools
        if self._chart:
            return self._chart.call(function_name, arguments)
        return json.dumps({"error": f"Unknown function: {function_name}"})
