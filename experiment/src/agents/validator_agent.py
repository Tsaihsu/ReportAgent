"""
ValidatorAgent: ReAct-based quality assessment.

Single LLM ReAct call that checks ALL aspects at once:
numerical accuracy, logical coherence, cross-section consistency,
and format issues.  Uses calculate/count_by_field/sum_field to
independently verify every numerical claim.
"""

from __future__ import annotations

import json
import re
from typing import Optional

from ..utils.types import (
    GeneratedSection, MaterialIndex, SectionSpec, StructuredContext,
    ValidationReport, ValidationIssue, ValidationLayer, IssueSeverity,
)
from ..llm.client import LLMClient
from ..llm.tools import WRITER_TOOLS, DataTools
from ..utils.logger import ReportAgentLogger


VALIDATOR_SYSTEM_PROMPT = """\
You are a Senior QA Validator for IEEE 829 software test reports.
Inspect the NEW section (after '=== BEGIN NEW SECTION ===') against
the previously approved sections above it.

## Tools
calculate(), count_by_field(), sum_field() — use these to verify
EVERY numerical claim against raw data. Never trust the section's numbers.

## Validation Rules (check ALL of them)
1. **Numerical accuracy**: does every number (test counts, pass rates,
   coverage %, defect counts) match the verified values from tools?
2. **Logical coherence**: does the section contradict itself?
   e.g. "all tests passed" + failure mentions; coverage > 100%.
3. **Cross-section consistency**: do numbers and terminology match
   previously approved sections?
4. **Format**: content too short (< 50 chars)?  Placeholders present
   (null, None, TBD, TODO, NaN, undefined)?
5. **Vague language**: where specific data should be present.

## CRITICAL: Output discipline

1. **Batch your tools**: in your FIRST round, call ALL tools you need at once — every
   count_by_field, sum_field, and calculate you anticipate. Do NOT spread them
   across multiple rounds. One round, all tools. Then observe, then output JSON.

2. **JSON first**: your visible response MUST start with `{` — the FIRST character
   you output must be the opening brace of the JSON object. No "Let me verify",
   no analysis, no commentary before the JSON. All reasoning stays INTERNAL.

3. **No preamble**: if you start with anything other than `{`, you have failed the task.
   Correct: `{"issues": [...], "approved": false}`
   Wrong: `Let me verify...\n\n{"issues": [...]}`

## Output: ONLY valid JSON. NOTHING else.
{"issues": [...], "approved": false}

- `severity`: "error" / "warning" / "suggestion"
- `location`: where in the section the issue is
- `description`: what's wrong
- `suggestion`: how to fix it
- `approved: true` → section passes; `approved: false` → needs revision.
- Report ALL issues in ONE response. Be thorough.
"""

REVISION_EXTRA = """
## Previous Validator Issues (from last check)
The section was rejected with these issues.  Verify whether each has been
fixed in the revised content below.

{previous_issues}

Report any issues that remain unfixed PLUS any new issues introduced.
"""


class ValidatorAgent:
    AGENT_NAME = "ValidatorAgent"

    def __init__(self, llm_client: LLMClient | None, logger: ReportAgentLogger | None = None,
                 config: dict | None = None, material_index: MaterialIndex | None = None):
        self._llm = llm_client
        self._logger = logger
        cfg = config or {}
        self._min_len = cfg.get("layer1_min_content_length", 50)
        self._tools = DataTools(material_index) if material_index else None
        self._tool_defs = WRITER_TOOLS if material_index else []

    def validate(self, section: GeneratedSection, plan: SectionSpec, context: StructuredContext,
                 material_index: MaterialIndex, previous_sections: list[GeneratedSection],
                 previous_issues: list[dict] | None = None) -> ValidationReport:
        """
        Run ReAct validation.

        When previous_issues is provided (revision path), includes them
        in the prompt so the Validator checks whether they've been fixed.
        """
        if not self._llm or not self._tools:
            # Fallback: L1 only
            issues = self._l1_format(section)
            return ValidationReport(
                section_id=section.section_id,
                approved=not any(i.severity == IssueSeverity.ERROR for i in issues),
                issues=issues,
            )

        prompt = self._build_check_prompt(section, previous_sections, previous_issues)

        try:
            resp = self._llm.chat(
                system_prompt=VALIDATOR_SYSTEM_PROMPT,
                user_prompt=prompt,
                tools=self._tool_defs,
                tool_executor=self._tools,
                agent_name=self.AGENT_NAME,
                purpose=f"validate_{section.section_id}",
                temperature=0.2,
                max_tokens=65536,
                max_tool_rounds=10,
                logger=self._logger,
            )
            issues = self._parse_response(resp.content, section.section_id)
        except Exception as e:
            self._log_err(f"ReAct validation failed: {e}")
            issues = self._l1_format(section)

        # L1 (format) temporarily disabled
        # issues.extend(self._l1_format(section))

        approved = all(i.severity != IssueSeverity.ERROR for i in issues)
        errs = sum(1 for i in issues if i.severity == IssueSeverity.ERROR)
        warns = sum(1 for i in issues if i.severity == IssueSeverity.WARNING)
        self._log(f"section '{section.section_id}' {'APPROVED' if approved else 'REJECTED'} "
                  f"(errors={errs}, warnings={warns}, total={len(issues)})")
        return ValidationReport(section_id=section.section_id, approved=approved, issues=issues)

    # ── L1: Format (deterministic safety net) ────────────────────────────
    def _l1_format(self, section: GeneratedSection) -> list[ValidationIssue]:
        issues = []
        if len(section.content.strip()) < self._min_len:
            issues.append(ValidationIssue(
                issue_id="L1_empty", severity=IssueSeverity.ERROR,
                layer=ValidationLayer.FORMAT,
                description=f"Section too short ({len(section.content.strip())} chars)",
                location=section.section_id,
                suggestion="Regenerate with sufficient content.",
            ))
        for pat, name in [
            (r'\bnull\b', 'null'), (r'\bNone\b', 'None'),
            (r'\bundefined\b', 'undefined'), (r'\bNaN\b', 'NaN'),
            (r'\bTBD\b', 'TBD'), (r'\bTODO\b', 'TODO'),
        ]:
            if re.search(pat, section.content):
                issues.append(ValidationIssue(
                    issue_id="L1_placeholder", severity=IssueSeverity.ERROR,
                    layer=ValidationLayer.FORMAT,
                    description=f"Placeholder '{name}' found",
                    location=section.section_id,
                    suggestion="Replace with actual data or gap notation.",
                ))
                break
        return issues

    # ── Prompt ──────────────────────────────────────────────────────────
    def _build_check_prompt(self, sec: GeneratedSection,
                            prev: list[GeneratedSection],
                            previous_issues: list[dict] | None = None) -> str:
        parts = []
        if prev:
            parts.append("## Previously Approved Sections (READ-ONLY)\n")
            per = max(1500, 40000 // max(len(prev), 1))
            for i, p in enumerate(prev, 1):
                parts.append(f"### [{i}] {p.title}\n\n{p.content[:per]}\n")
            parts.append("---\n")
        parts.append(
            "=== BEGIN NEW SECTION TO VALIDATE ===\n\n"
            f"## {sec.title}\n\n{sec.content}\n\n"
            "=== END NEW SECTION ===\n"
        )
        if previous_issues:
            parts.append(REVISION_EXTRA.format(
                previous_issues=json.dumps(previous_issues, indent=2)
            ))
        else:
            parts.append(
                "\nValidate: check ALL rules (numerical, logical, coherence, "
                "format). Call tools to verify numbers. Return JSON.\n"
            )
        return "\n\n".join(parts)

    # ── JSON parsing ────────────────────────────────────────────────────
    def _parse_response(self, text: str, sid: str) -> list[ValidationIssue]:
        try:
            data = self._extract_json(text)
        except Exception:
            return [ValidationIssue(
                issue_id=f"parse_error_{sid}",
                severity=IssueSeverity.ERROR,
                layer=ValidationLayer.FORMAT,
                description="Validator did not output valid JSON.",
                location=sid,
                suggestion="Regenerate validation in JSON format.",
            )]
        return [
            ValidationIssue(
                issue_id=f"{sid}_{j}",
                severity=self._sev(i.get("severity", "warning")),
                layer=self._map_layer(i.get("layer", "logic")),
                description=i.get("description", ""),
                location=i.get("location", sid),
                suggestion=i.get("suggestion", ""),
            )
            for j, i in enumerate(data.get("issues", []))
        ]

    @staticmethod
    def _extract_json(text: str) -> dict:
        # Try raw
        try:
            return json.loads(text.strip())
        except json.JSONDecodeError:
            pass
        # Try ```json ... ``` fence
        m = re.search(r'```(?:json)?\s*\n?(.*?)\n?```', text, re.DOTALL)
        if m:
            try:
                return json.loads(m.group(1).strip())
            except json.JSONDecodeError:
                pass
        # Try last { ... } block
        depth = 0
        start = -1
        for i, ch in enumerate(text):
            if ch == '{':
                if depth == 0:
                    start = i
                depth += 1
            elif ch == '}':
                depth -= 1
                if depth == 0 and start >= 0:
                    try:
                        return json.loads(text[start:i + 1])
                    except json.JSONDecodeError:
                        start = -1
        raise ValueError("No valid JSON found")

    @staticmethod
    def _sev(s: str) -> IssueSeverity:
        s = s.lower()
        if s in ("error", "critical"):
            return IssueSeverity.ERROR
        if s in ("warning", "major"):
            return IssueSeverity.WARNING
        return IssueSeverity.SUGGESTION

    @staticmethod
    def _map_layer(layer: str) -> ValidationLayer:
        m = layer.lower()
        if "format" in m:
            return ValidationLayer.FORMAT
        if "data" in m or "numerical" in m or "accuracy" in m:
            return ValidationLayer.DATA_ACCURACY
        if "coherence" in m:
            return ValidationLayer.COHERENCE
        return ValidationLayer.LOGIC

    def _log(self, m: str):
        if self._logger:
            self._logger.logger.info(f"{self.AGENT_NAME}: {m}")

    def _log_err(self, m: str):
        if self._logger:
            self._logger.logger.error(f"{self.AGENT_NAME}: {m}")
