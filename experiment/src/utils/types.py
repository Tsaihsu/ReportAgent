"""
Core data types for ReportAgent.

All inter-agent communication uses typed dataclass objects
to ensure loose coupling and type safety.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any, Optional


# ── Enumerations ────────────────────────────────────────────────────────────

class ReportType(str, Enum):
    SYSTEM_TEST = "system_test"
    ACCEPTANCE_TEST = "acceptance_test"
    PERFORMANCE_TEST = "performance_test"
    INTEGRATION_TEST = "integration_test"


class SectionPriority(str, Enum):
    MANDATORY = "mandatory"
    RECOMMENDED = "recommended"
    OPTIONAL = "optional"


class GenerationStrategy(str, Enum):
    DATA_DENSE = "DATA_DENSE"
    NARRATIVE = "NARRATIVE"
    CONCLUSION = "CONCLUSION"
    HISTORICAL_UPDATE = "HISTORICAL_UPDATE"


class NarrativeRole(str, Enum):
    OVERVIEW = "overview"
    DETAIL = "detail"
    PROBLEM_FOCUS = "problem_focus"
    COMPARISON = "comparison"


class IssueSeverity(str, Enum):
    ERROR = "error"
    WARNING = "warning"
    SUGGESTION = "suggestion"


class ValidationLayer(str, Enum):
    FORMAT = "format"
    DATA_ACCURACY = "data_accuracy"
    LOGIC = "logic"
    COHERENCE = "coherence"


class TestStatus(str, Enum):
    PASSED = "passed"
    FAILED = "failed"
    SKIPPED = "skipped"
    ERROR = "error"
    XFAILED = "xfailed"


class DefectSeverity(str, Enum):
    CRITICAL = "critical"
    HIGH = "high"
    MAJOR = "major"
    MEDIUM = "medium"
    MINOR = "minor"
    LOW = "low"


class AgentState(str, Enum):
    INIT = "INIT"
    PLANNING = "PLANNING"
    READING = "READING"
    SEARCHING = "SEARCHING"
    WRITING = "WRITING"
    VALIDATING = "VALIDATING"
    REFINING = "REFINING"
    ASSEMBLING = "ASSEMBLING"
    DONE = "DONE"
    ERROR = "ERROR"


# ── Material Index Types ────────────────────────────────────────────────────

@dataclass
class TestCaseEntity:
    id: str
    name: str
    status: TestStatus
    duration: float
    component: str = ""
    file_path: str = ""
    error_message: Optional[str] = None
    metadata: dict = field(default_factory=dict)


@dataclass
class DefectEntity:
    id: str
    title: str
    severity: DefectSeverity
    status: str
    component: str
    root_cause: str
    expected_behavior: str
    observed_behavior: str
    reproduction_steps: list[str] = field(default_factory=list)
    line_number: Optional[int] = None
    file_path: str = ""
    metadata: dict = field(default_factory=dict)


@dataclass
class PerformanceMetric:
    endpoint: str
    method: str
    request_count: int
    failure_count: int
    median_ms: float
    avg_ms: float
    p95_ms: float
    p99_ms: float
    max_ms: float
    throughput_rps: float
    metadata: dict = field(default_factory=dict)


@dataclass
class CoverageData:
    file_path: str
    lines_covered: int
    lines_total: int
    branches_covered: int
    branches_total: int
    percent_covered: float


@dataclass
class SecurityIssue:
    id: str
    title: str
    severity: str
    confidence: str
    file_path: str
    line_number: int
    cwe_id: Optional[int] = None
    description: str = ""


@dataclass
class LintIssue:
    file_path: str
    line: int
    column: int
    severity: str
    linter: str
    rule_id: str
    message: str


@dataclass
class MaterialIndex:
    """Unified, normalized representation of all test artifacts."""
    test_cases: list[TestCaseEntity] = field(default_factory=list)
    defects: list[DefectEntity] = field(default_factory=list)
    performance_metrics: list[PerformanceMetric] = field(default_factory=list)
    coverage_data: list[CoverageData] = field(default_factory=list)
    security_issues: list[SecurityIssue] = field(default_factory=list)
    lint_issues: list[LintIssue] = field(default_factory=list)
    execution_summary: dict = field(default_factory=dict)
    semantic_links: list[dict] = field(default_factory=list)
    raw_artifacts: dict[str, str] = field(default_factory=dict)

    @property
    def total_tests(self) -> int:
        return len(self.test_cases)

    @property
    def passed_tests(self) -> int:
        return sum(1 for t in self.test_cases if t.status == TestStatus.PASSED)

    @property
    def failed_tests(self) -> int:
        return sum(1 for t in self.test_cases if t.status == TestStatus.FAILED)

    @property
    def pass_rate(self) -> float:
        total = self.total_tests
        if total == 0:
            return 0.0
        return self.passed_tests / total

    @property
    def total_defects(self) -> int:
        return len(self.defects)

    @property
    def critical_defects(self) -> int:
        return sum(1 for d in self.defects if d.severity == DefectSeverity.CRITICAL)

    @property
    def overall_coverage(self) -> float:
        if not self.coverage_data:
            return 0.0
        total_lines = sum(c.lines_total for c in self.coverage_data)
        covered_lines = sum(c.lines_covered for c in self.coverage_data)
        if total_lines == 0:
            return 0.0
        return covered_lines / total_lines

    def get_defects_by_severity(self) -> dict[str, int]:
        result: dict[str, int] = {}
        for d in self.defects:
            result[d.severity.value] = result.get(d.severity.value, 0) + 1
        return result

    def get_defects_by_component(self) -> dict[str, int]:
        result: dict[str, int] = {}
        for d in self.defects:
            result[d.component] = result.get(d.component, 0) + 1
        return result

    def get_tests_by_status(self) -> dict[str, int]:
        result: dict[str, int] = {}
        for t in self.test_cases:
            result[t.status.value] = result.get(t.status.value, 0) + 1
        return result


# ── Blueprint Types ─────────────────────────────────────────────────────────

@dataclass
class DataMapping:
    requirement: str
    data_slice: str
    confidence: float
    found: bool = True
    description: str = ""


@dataclass
class ChartSpec:
    chart_type: str  # bar, line, pie, table
    title: str
    data_references: list[str] = field(default_factory=list)
    columns: list[str] = field(default_factory=list)


@dataclass
class TextOutline:
    role: NarrativeRole
    key_points: list[str] = field(default_factory=list)
    data_dependencies: list[str] = field(default_factory=list)


@dataclass
class SectionSpec:
    section_id: str
    title: str
    section_number: str  # e.g. "5.2.1"
    priority: SectionPriority = SectionPriority.MANDATORY
    generation_strategy: GenerationStrategy = GenerationStrategy.NARRATIVE
    data_mappings: list[DataMapping] = field(default_factory=list)
    chart_plans: list[ChartSpec] = field(default_factory=list)
    text_outline: list[TextOutline] = field(default_factory=list)
    formatting_constraints: dict = field(default_factory=dict)
    cross_references: list[str] = field(default_factory=list)
    content_requirements: str = ""
    emphasis_level: int = 1
    metadata: dict = field(default_factory=dict)


@dataclass
class ReportBlueprint:
    """Complete, chapter-level generation plan."""
    report_type: ReportType = ReportType.SYSTEM_TEST
    title: str = ""
    audience: str = ""
    sections: list[SectionSpec] = field(default_factory=list)
    metadata: dict = field(default_factory=dict)
    created_at: str = field(default_factory=lambda: datetime.now().isoformat())

    def get_section(self, section_id: str) -> Optional[SectionSpec]:
        for s in self.sections:
            if s.section_id == section_id:
                return s
        return None


# ── Agent Communication Types ───────────────────────────────────────────────

@dataclass
class InformationRequest:
    request_id: str
    category: str  # "internal" | "external"
    query: str
    context: str  # why this is needed
    preferred_format: str = "structured"
    source_hint: Optional[str] = None
    # Data category for Searcher: "test_execution" | "defects" | "performance"
    # | "coverage" | "security" | "lint" | "raw" | "all"
    data_category: str = "all"


@dataclass
class RetrievedInformation:
    request_id: str
    content: str
    source: str
    relevance_score: float
    found: bool = True
    metadata: dict = field(default_factory=dict)


@dataclass
class StructuredContext:
    """Context assembled by the Searcher for a section."""
    section_id: str
    internal_data: list[RetrievedInformation] = field(default_factory=list)
    external_knowledge: list[RetrievedInformation] = field(default_factory=list)
    data_summaries: dict = field(default_factory=dict)
    is_sufficient: bool = False
    remaining_gaps: list[str] = field(default_factory=list)


@dataclass
class GeneratedSection:
    section_id: str
    title: str
    content: str
    strategy: GenerationStrategy
    iteration: int = 0
    metadata: dict = field(default_factory=dict)


@dataclass
class ValidationIssue:
    issue_id: str
    severity: IssueSeverity
    layer: ValidationLayer
    description: str
    location: str  # text reference in the section
    suggestion: str = ""
    reported_value: Optional[str] = None
    expected_value: Optional[str] = None


@dataclass
class ValidationReport:
    section_id: str
    approved: bool
    issues: list[ValidationIssue] = field(default_factory=list)
    scores: dict[str, float] = field(default_factory=dict)
    metadata: dict = field(default_factory=dict)

    @property
    def error_count(self) -> int:
        return sum(1 for i in self.issues if i.severity == IssueSeverity.ERROR)

    @property
    def warning_count(self) -> int:
        return sum(1 for i in self.issues if i.severity == IssueSeverity.WARNING)

    def has_unfixable_issues(self) -> bool:
        """Issues that can't be fixed by rewriting (data missing, deep contradictions)."""
        return any(
            i.layer in (ValidationLayer.DATA_ACCURACY, ValidationLayer.COHERENCE)
            and i.severity == IssueSeverity.ERROR
            for i in self.issues
        )


@dataclass
class FinalReport:
    title: str
    body: str
    traceability_matrix: str
    quality_report: str
    missing_materials_checklist: str
    sections: list[GeneratedSection] = field(default_factory=list)
    metadata: dict = field(default_factory=dict)


# ── LLM Interaction Types ───────────────────────────────────────────────────

@dataclass
class LLMCallRecord:
    """Complete record of a single LLM API call."""
    call_id: str
    agent_name: str
    purpose: str
    model: str
    provider: str
    timestamp: str = field(default_factory=lambda: datetime.now().isoformat())
    system_prompt: str = ""
    user_prompt: str = ""
    response: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    duration_ms: float = 0.0
    tool_calls: list = field(default_factory=list)  # ReAct tool calls across all rounds
    rounds: list = field(default_factory=list)  # Per-round details: [{round, role, content, tool_calls}]
    error: Optional[str] = None


@dataclass
class AgentTransition:
    """Record of a state transition between agents."""
    transition_id: str
    from_agent: str
    to_agent: str
    from_state: AgentState
    to_state: AgentState
    timestamp: str = field(default_factory=lambda: datetime.now().isoformat())
    input_summary: str = ""
    output_summary: str = ""
    metadata: dict = field(default_factory=dict)


# ── Experiment Run Types ────────────────────────────────────────────────────

@dataclass
class ExperimentRun:
    run_id: str
    experiment_name: str
    variant: str
    project_name: str
    start_time: str = field(default_factory=lambda: datetime.now().isoformat())
    end_time: Optional[str] = None
    agent_transitions: list[AgentTransition] = field(default_factory=list)
    llm_calls: list[LLMCallRecord] = field(default_factory=list)
    token_usage: dict[str, dict[str, int]] = field(default_factory=dict)
    final_report: Optional[FinalReport] = None
    evaluation_scores: dict[str, float] = field(default_factory=dict)
    metadata: dict = field(default_factory=dict)

    def total_input_tokens(self) -> int:
        return sum(c.input_tokens for c in self.llm_calls)

    def total_output_tokens(self) -> int:
        return sum(c.output_tokens for c in self.llm_calls)

    def total_tokens(self) -> int:
        return self.total_input_tokens() + self.total_output_tokens()

    def tokens_by_agent(self) -> dict[str, dict[str, int]]:
        result: dict[str, dict[str, int]] = {}
        for c in self.llm_calls:
            if c.agent_name not in result:
                result[c.agent_name] = {"input": 0, "output": 0, "total": 0, "calls": 0}
            result[c.agent_name]["input"] += c.input_tokens
            result[c.agent_name]["output"] += c.output_tokens
            result[c.agent_name]["total"] += c.total_tokens
            result[c.agent_name]["calls"] += 1
        return result
