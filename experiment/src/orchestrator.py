"""
ReportAgent Orchestrator — coordinates the multi-agent iterative workflow.

Correct flow:
  INIT → PLANNING → [READER ⇄ SEARCHER] → WRITING → VALIDATING → DONE
                                                   ↓ (rejected)
                                              [READER ⇄ SEARCHER] → WRITING → ...

Key design rules:
  1. Validator rejection → Orchestrator sends feedback to READER (not Searcher).
  2. Reader analyzes what's missing → formulates new requests → Searcher retrieves.
  3. Context is MERGED (old data replaced), not EXTENDED.
  4. Approved sections are never modified.
  5. Cross-section inconsistencies are recorded, not retroactively fixed.
"""

from __future__ import annotations

import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Optional

from .utils.types import (
    AgentState, AgentTransition, ExperimentRun, FinalReport,
    GeneratedSection, InformationRequest, IssueSeverity,
    MaterialIndex, ReportBlueprint, StructuredContext,
    ValidationLayer, ValidationReport,
)
from .llm.tools import DataTools
from .llm.chart_tools import ChartTools
from .utils.logger import ReportAgentLogger
from .utils.context_manager import AdaptiveContextManager
from .llm.client import LLMClient
from .data.loader import ArtifactLoader
from .export.word_exporter import WordExporter


class Orchestrator:
    """Central coordinator for ReportAgent."""

    def __init__(
        self,
        llm_client: LLMClient,
        project_dir: Path,
        run_dir: Path,
        experiment_name: str = "reportagent-large",
        variant: str = "reportagent_large",
        config: Optional[dict] = None,
    ):
        self.llm_client = llm_client
        self.project_dir = Path(project_dir)
        self.run_dir = Path(run_dir)
        self.experiment_name = experiment_name
        self.variant = variant
        self.config = config or {}

        self.logger = ReportAgentLogger(
            run_dir=run_dir,
            experiment_name=experiment_name,
            console_level=self.config.get("logging", {}).get("console_level", "INFO"),
            file_level=self.config.get("logging", {}).get("file_level", "DEBUG"),
        )

        agent_cfg = self.config.get("agents", {})
        model_max = {"deepseek": 900000, "openai": 128000, "anthropic": 200000}.get(
            llm_client.provider, 64000
        )
        self.context_mgr = AdaptiveContextManager(
            max_tokens=model_max,
            threshold_ratio=agent_cfg.get("orchestrator", {}).get("adaptive_context_threshold_ratio", 0.8),
        )

        self.max_iterations = agent_cfg.get("orchestrator", {}).get("max_iterations", 3)
        self.stall_threshold = agent_cfg.get("orchestrator", {}).get("stall_threshold", 2)
        self.max_search_rounds = agent_cfg.get("reader", {}).get("max_search_rounds", 5)

        self.current_state = AgentState.INIT
        self.transitions: list[AgentTransition] = []
        self.llm_calls: list = []

        self.current_run = ExperimentRun(
            run_id=f"run_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:8]}",
            experiment_name=experiment_name,
            variant=variant,
            project_name=project_dir.name,
        )

        self._planning_agent = None
        self._reader_agent = None
        self._searcher_agent = None
        self._writer_agent = None
        self._validator_agent = None
        self._material_index: MaterialIndex | None = None

    @property
    def planning_agent(self):
        if self._planning_agent is None:
            from .agents.planning_agent import PlanningAgent
            self._planning_agent = PlanningAgent(self.llm_client, self.logger)
        return self._planning_agent

    @property
    def reader_agent(self):
        if self._reader_agent is None:
            from .agents.reader_agent import ReaderAgent
            self._reader_agent = ReaderAgent(self.llm_client, self.logger)
        return self._reader_agent

    @property
    def searcher_agent(self):
        if self._searcher_agent is None:
            from .agents.searcher_agent import SearcherAgent
            self._searcher_agent = SearcherAgent(
                logger=self.logger,
                llm_client=self.llm_client,
            )
        return self._searcher_agent

    @property
    def writer_agent(self):
        if self._writer_agent is None:
            from .agents.writer_agent import WriterAgent
            chart_tools = ChartTools(str(self.run_dir / "outputs"))
            self._writer_agent = WriterAgent(self.llm_client, self.logger,
                                             material_index=self._material_index,
                                             chart_tools=chart_tools)
        return self._writer_agent

    @property
    def validator_agent(self):
        if self._validator_agent is None:
            from .agents.validator_agent import ValidatorAgent
            agent_cfg = self.config.get("agents", {})
            self._validator_agent = ValidatorAgent(
                self.llm_client, self.logger,
                config=agent_cfg.get("validator", {}),
                material_index=self._material_index,
            )
        return self._validator_agent

    # ── Main Workflow ────────────────────────────────────────────────────

    def run(self) -> ExperimentRun:
        """Execute the complete report generation workflow."""
        self.logger.logger.info(f"====== Starting ReportAgent run: {self.current_run.run_id} ======")
        self.logger.logger.info(
            f"Project: {self.project_dir.name} | Variant: {self.variant} | "
            f"Model: {self.llm_client.model}"
        )

        try:
            # Phase 1: Load artifacts
            self._transition(AgentState.INIT, AgentState.PLANNING, "Orchestrator", "ArtifactLoader")
            material_index = self._load_artifacts()
            requirements = self._load_requirements()

            # Phase 2: Planning
            self._transition(AgentState.PLANNING, AgentState.PLANNING, "ArtifactLoader", "PlanningAgent")
            blueprint = self.planning_agent.plan(requirements, material_index)
            self._transition(AgentState.PLANNING, AgentState.READING, "PlanningAgent", "Orchestrator")
            self.logger.logger.info(f"Blueprint: {len(blueprint.sections)} sections")

            # Phase 3: Per-section generation loop
            approved_sections: list[GeneratedSection] = []

            for i, section_spec in enumerate(blueprint.sections):
                self.logger.logger.info(
                    f"--- Section {i+1}/{len(blueprint.sections)}: "
                    f"{section_spec.section_number} {section_spec.title} ---"
                )
                generated = self._process_section(
                    section_spec, material_index, approved_sections
                )
                approved_sections.append(generated)
                self.logger.logger.info(
                    f"Section {section_spec.section_id}: finalized "
                    f"(iter={generated.iteration}, stalled={generated.metadata.get('stalled', False)})"
                )

            # Phase 4: Assembly
            self._transition(AgentState.VALIDATING, AgentState.ASSEMBLING, "ValidatorAgent", "Orchestrator")
            final_report = self._assemble_report(blueprint, approved_sections, material_index)
            self._transition(AgentState.ASSEMBLING, AgentState.DONE, "Orchestrator", "Orchestrator")

            self.logger.log_final_report(final_report)
            self.current_run.final_report = final_report

            # ── Phase 5: Export to Word ──
            self._export_word(final_report, blueprint)

            self.logger.logger.info(f"====== ReportAgent run complete: {self.current_run.run_id} ======")

        except Exception as e:
            self.logger.log_error("Orchestrator", e, f"State: {self.current_state.value}")
            self._transition(self.current_state, AgentState.ERROR, "Orchestrator", "Orchestrator")
            raise
        finally:
            self._finalize_run()

        return self.current_run

    # ── Section Processing ────────────────────────────────────────────────

    def _process_section(
        self,
        section_spec,
        material_index: MaterialIndex,
        previous_approved: list[GeneratedSection],
    ) -> GeneratedSection:
        """Process a single section: Reader → Searcher → Writer → Validator."""

        # ── Phase 1: Reader assesses information needs ──
        self._transition(AgentState.READING, AgentState.READING, "Orchestrator", "ReaderAgent")
        requests = self.reader_agent.assess_information_needs(
            section_spec, material_index, previous_approved
        )
        self.logger.logger.info(
            f"  Reader: {len(requests)} requests "
            f"(categories: {[getattr(r, 'data_category', 'all') for r in requests]})"
        )

        # ── Phase 2: Reader-Searcher loop ──
        self._transition(AgentState.READING, AgentState.SEARCHING, "ReaderAgent", "SearcherAgent")
        context = self._reader_searcher_loop(
            section_spec, requests, material_index
        )

        # ── Phase 3: Writer generates ──
        self._transition(AgentState.SEARCHING, AgentState.WRITING, "SearcherAgent", "WriterAgent")
        section = self.writer_agent.write_section(
            section_spec, context, previous_approved
        )

        # ── Phase 4: Validator loop ──
        self._transition(AgentState.WRITING, AgentState.VALIDATING, "WriterAgent", "ValidatorAgent")
        section = self._validator_loop(
            section, section_spec, context, material_index, previous_approved
        )

        return section

    def _reader_searcher_loop(
        self,
        section_spec,
        requests: list[InformationRequest],
        material_index: MaterialIndex,
    ) -> StructuredContext:
        """
        Reader and Searcher iterate: Reader requests → Searcher retrieves →
        Reader evaluates sufficiency → if insufficient, Reader formulates
        follow-up requests.
        """
        all_data: list = []

        for round_num in range(self.max_search_rounds):
            self.logger.logger.info(
                f"  Search round {round_num+1}/{self.max_search_rounds}: "
                f"{len(requests)} requests"
            )

            # Searcher retrieves
            self._transition(AgentState.READING, AgentState.SEARCHING, "ReaderAgent", "SearcherAgent")
            results = self.searcher_agent.search(requests, material_index)
            found_count = sum(1 for r in results if r.found)
            self.logger.logger.info(
                f"  Searcher: {found_count}/{len(results)} results found"
            )

            # Merge into accumulated data (REPLACE categories, don't EXTEND)
            if all_data:
                all_data = self._merge_retrieved(all_data, results)
            else:
                all_data = results

            # Reader evaluates sufficiency
            self._transition(AgentState.SEARCHING, AgentState.READING, "SearcherAgent", "ReaderAgent")
            is_sufficient, follow_up = self.reader_agent.evaluate_sufficiency(
                section_spec, requests, results
            )
            self.logger.logger.info(
                f"  Reader: sufficient={is_sufficient}"
                + (f", follow-ups={len(follow_up)}" if follow_up else "")
            )

            if is_sufficient or not follow_up:
                break

            requests = follow_up

        return self.searcher_agent.assemble_context(section_spec.section_id, all_data)

    def _validator_loop(
        self,
        section: GeneratedSection,
        section_spec,
        context: StructuredContext,
        material_index: MaterialIndex,
        previous_approved: list[GeneratedSection],
    ) -> GeneratedSection:
        """Validator checks quality → if rejected, route to Reader → Searcher → Writer."""

        current_section = section
        issue_history: list[int] = []

        previous_issues: list[dict] | None = None
        for iteration in range(self.max_iterations):
            validation = self.validator_agent.validate(
                current_section, section_spec, context,
                material_index, previous_approved,
                previous_issues=previous_issues,
            )
            previous_issues = [
                {"severity": i.severity.value, "layer": i.layer.value,
                 "description": i.description, "suggestion": i.suggestion}
                for i in validation.issues
            ]
            issue_count = len(validation.issues)
            issue_history.append(issue_count)

            self.logger.logger.info(
                f"  Validator (iter {iteration+1}): {validation.error_count} errors, "
                f"{validation.warning_count} warnings, approved={validation.approved}"
            )

            self.logger.log_section_output(
                section_spec.section_id, current_section.content,
                iteration, validation.approved,
                [{"severity": i.severity.value, "layer": i.layer.value,
                  "description": i.description} for i in validation.issues]
            )

            if validation.approved:
                current_section.iteration = iteration + 1
                return current_section

            # Stall detection
            if self._detect_stall(issue_history):
                self.logger.logger.warning(
                    f"  Stall detected for {section_spec.section_id}: "
                    f"issue counts {issue_history}"
                )
                current_section.iteration = iteration + 1
                current_section.metadata["stalled"] = True
                current_section.metadata["remaining_issues"] = issue_count
                return current_section

            # ── Route based on error type ──
            if self._is_format_only(validation):
                # Case 1: Only L1 format errors → Writer fixes directly
                self._transition(AgentState.VALIDATING, AgentState.WRITING,
                                 "ValidatorAgent", "WriterAgent")
                feedback = self._format_feedback(validation)
                current_section = self.writer_agent.revise_current_section(
                    current_section, feedback, context, previous_approved
                )
            else:
                # Case 2: Data/Logic/Coherence errors → Reader re-analyzes
                self._transition(AgentState.VALIDATING, AgentState.READING,
                                 "ValidatorAgent", "ReaderAgent")
                self.logger.logger.info("  Routing to Reader for gap analysis...")

                new_requests = self.reader_agent.analyze_validator_feedback(
                    section_spec, validation, context, previous_approved
                )
                self.logger.logger.info(
                    f"  Reader produced {len(new_requests)} new requests after Validator feedback"
                )

                if new_requests:
                    self._transition(AgentState.READING, AgentState.SEARCHING,
                                     "ReaderAgent", "SearcherAgent")
                    new_data = self.searcher_agent.search(new_requests, material_index)
                    context = self.searcher_agent.merge_context(context, new_data)

                self._transition(AgentState.SEARCHING, AgentState.WRITING,
                                 "SearcherAgent", "WriterAgent")
                feedback = self._format_feedback(validation)
                current_section = self.writer_agent.revise_current_section(
                    current_section, feedback, context, previous_approved
                )

            self._transition(AgentState.WRITING, AgentState.VALIDATING,
                             "WriterAgent", "ValidatorAgent")

        return current_section

    # ── Helpers ───────────────────────────────────────────────────────────

    @staticmethod
    def _merge_retrieved(
        existing: list,
        new: list,
    ) -> list:
        """Merge new results into existing, replacing categories that appear in new."""
        new_categories = set()
        for info in new:
            cat = info.metadata.get("category", "unknown") if hasattr(info, 'metadata') else "unknown"
            new_categories.add(cat)

        kept = [
            info for info in existing
            if (info.metadata.get("category", "unknown") if hasattr(info, 'metadata') else "unknown")
            not in new_categories
        ]
        return kept + new

    @staticmethod
    def _is_format_only(validation: ValidationReport) -> bool:
        """Check if all issues are L1 format issues only."""
        return all(i.layer == ValidationLayer.FORMAT for i in validation.issues)

    @staticmethod
    def _format_feedback(validation: ValidationReport) -> str:
        lines = ["## Validator Feedback\n"]
        for issue in validation.issues:
            lines.append(
                f"- [{issue.severity.value.upper()}] [{issue.layer.value}] {issue.description}\n"
                f"  Location: {issue.location}\n"
                f"  Suggestion: {issue.suggestion}"
            )
        return "\n".join(lines)

    def _detect_stall(self, issue_history: list[int]) -> bool:
        if len(issue_history) < 2:
            return False
        return (
            issue_history[-1] >= issue_history[-2]
            and len(issue_history) >= self.stall_threshold
        )

    # ── Assembly ──────────────────────────────────────────────────────────

    def _assemble_report(self, blueprint, sections, material_index) -> FinalReport:
        self.logger.logger.info("Assembling final report...")
        front_matter = self._build_front_matter(blueprint, material_index)
        toc = self._build_toc(sections)
        body = front_matter + toc + "\n".join(
            f"## {s.title}\n\n{s.content}\n" for s in sections
        )
        traceability = self._build_traceability(sections)
        quality = self._build_quality(sections)
        missing = self._build_missing_checklist(blueprint, material_index)

        # Append the three appendices to the report body so that the
        # assembled markdown report contains them as well as the Word export.
        body += "\n\n---\n\n" + traceability + "\n\n---\n\n" + quality + "\n\n---\n\n" + missing

        return FinalReport(
            title=blueprint.title or f"Test Report — {self.project_dir.name}",
            body=body,
            traceability_matrix=traceability,
            quality_report=quality,
            missing_materials_checklist=missing,
            sections=sections,
            metadata={"project": self.project_dir.name},
        )

    def _build_front_matter(self, blueprint, mi) -> str:
        s = mi.execution_summary
        return (
            f"# {blueprint.title or 'Software Test Report'}\n\n"
            f"**Document Control**\n\n"
            f"| Field | Value |\n|-------|-------|\n"
            f"| Report Type | {blueprint.report_type.value} |\n"
            f"| Target Audience | {blueprint.audience or 'Engineering Team'} |\n"
            f"| Generated | {datetime.now().strftime('%Y-%m-%d %H:%M:%S')} |\n"
            f"| Standard | IEEE 829-2008 |\n"
            f"| System | ReportAgent (automated generation) |\n\n"
            f"---\n\n"
            f"## Executive Summary\n\n"
            f"Testing completed for **{self.project_dir.name}**.\n\n"
            f"- Total test cases: {s.get('total_tests', 'N/A')}\n"
            f"- Pass rate: {s.get('pass_rate', 0)*100:.1f}%\n"
            f"- Defects: {s.get('total_defects', 'N/A')}\n\n"
            f"**Approvals**\n\n"
            f"| Role | Name | Date | Signature |\n|------|------|------|-----------|\n"
            f"| Author | ReportAgent | {datetime.now().strftime('%Y-%m-%d')} | Automated |\n"
            f"| Reviewer | ________ | ________ | ________ |\n"
            f"| Approver | ________ | ________ | ________ |\n\n---\n\n"
        )

    def _build_toc(self, sections) -> str:
        lines = ["# Table of Contents\n"]
        for i, s in enumerate(sections, 1):
            lines.append(f"{i}. {s.title}")
        return "\n".join(lines) + "\n\n---\n\n"

    def _build_traceability(self, sections) -> str:
        lines = ["# Appendix A: Evidence Traceability Matrix\n\n"]
        lines.append("| ID | Claim | Source |\n|----|-------|--------|\n")
        tid = 1
        import re
        for s in sections:
            for n in re.findall(r'\d+(?:\.\d+)?%?', s.content)[:3]:
                lines.append(f"| T-{tid:04d} | {s.title}: {n} | {s.section_id} |\n")
                tid += 1
        return "\n".join(lines)

    def _build_quality(self, sections) -> str:
        lines = ["# Appendix B: Quality Self-Assessment\n\n"]
        lines.append("| Section | Iterations | Status |\n|---------|-----------|--------|\n")
        for s in sections:
            status = "Stalled" if s.metadata.get("stalled") else "Approved"
            lines.append(f"| {s.title} | {s.iteration} | {status} |\n")
        return "\n".join(lines)

    def _build_missing_checklist(self, blueprint, mi) -> str:
        lines = ["# Missing Materials Checklist\n\n"]
        missing = 0
        for s in blueprint.sections:
            for dm in s.data_mappings:
                if not dm.found:
                    lines.append(f"- {s.title}: {dm.requirement}\n")
                    missing += 1
        if missing == 0:
            lines.append("No missing materials.\n")
        return "\n".join(lines)

    # ── State & Data ─────────────────────────────────────────────────────

    def _export_word(self, final_report: FinalReport, blueprint):
        """Generate a Word (.docx) version of the final report."""
        output_format = self.config.get("output_format", "both")
        if output_format not in ("word", "both"):
            return
        try:
            output_dir = self.run_dir / "outputs"
            output_dir.mkdir(parents=True, exist_ok=True)
            output_path = output_dir / "final_report.docx"

            exporter = WordExporter()
            doc_path = exporter.export(
                final_report,
                output_path=output_path,
                project_name=self.project_dir.name,
            )
            self.logger.logger.info(f"Word report saved: {doc_path}")
        except Exception as e:
            self.logger.logger.error(f"Word export failed (non-fatal): {e}")

    def _transition(self, from_state, to_state, from_agent, to_agent):
        self.current_state = to_state
        t = AgentTransition(
            transition_id="",
            from_agent=from_agent, to_agent=to_agent,
            from_state=from_state, to_state=to_state,
            input_summary=f"Entering {to_state.value} via {to_agent}",
        )
        self.transitions.append(t)
        self.current_run.agent_transitions.append(t)
        self.logger.log_transition(t)

    def _load_artifacts(self) -> MaterialIndex:
        self.logger.logger.info(f"Loading artifacts from {self.project_dir}")
        loader = ArtifactLoader(self.project_dir)
        mi = loader.load_all()
        self._material_index = mi  # Store for WriterAgent function calling
        self.logger.logger.info(
            f"Loaded: {mi.total_tests} tests, {mi.total_defects} defects, "
            f"{len(mi.coverage_data)} coverage, {len(mi.performance_metrics)} perf, "
            f"{len(mi.security_issues)} security"
        )
        return mi

    def _load_requirements(self) -> str:
        req = self.project_dir / "REQUIREMENTS.md"
        if req.exists():
            return req.read_text(encoding="utf-8")
        return "Generate a complete IEEE 829 software test report."

    def _finalize_run(self):
        self.current_run.end_time = datetime.now().isoformat()
        self.current_run.llm_calls = self.llm_calls
        self.logger.log_run_summary(self.current_run)
