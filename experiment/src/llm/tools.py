"""
Data retrieval tools for function calling.

These tools provide agents (especially Writer) with EXACT numerical data
from MaterialIndex, preventing LLM hallucinations on numbers.

All functions return deterministic, verified data — never LLM-generated text.
"""

from __future__ import annotations

import json
from typing import Any, Optional

from ..utils.types import MaterialIndex


# ── Tool Definitions (OpenAI/DeepSeek function calling format) ────────────

WRITER_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "calculate",
            "description": (
                "Perform EXACT arithmetic. ALWAYS call this for ANY calculation — "
                "never compute numbers in your head. "
                "Supported: +, -, *, /, %, parentheses. "
                "Example: calculate(expression='(68/81)*100') for pass rate percentage. "
                "Example: calculate(expression='828/884*100') for coverage percentage. "
                "Example: calculate(expression='3+5+2') for severity sum."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "expression": {
                        "type": "string",
                        "description": "Arithmetic expression to evaluate, e.g. '(68/81)*100'",
                    },
                },
                "required": ["expression"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "count_by_field",
            "description": (
                "GROUP BY count. Count how many entities have each value of a field. "
                "Example: count_by_field(entity_type='defects', field='severity') → {critical: 3, major: 5, minor: 2}. "
                "Example: count_by_field(entity_type='test_cases', field='status') → {passed: 68, failed: 9, skipped: 2, error: 1, xfailed: 1}."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "entity_type": {
                        "type": "string",
                        "enum": ["test_cases", "defects", "performance_metrics", "coverage_data", "security_issues", "lint_issues"],
                        "description": "Which entity type to count.",
                    },
                    "field": {
                        "type": "string",
                        "description": "Which field to group by, e.g. 'status', 'severity', 'component'.",
                    },
                },
                "required": ["entity_type", "field"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "sum_field",
            "description": (
                "SUM a numerical field across ALL entities. Use this for totals like "
                "total covered lines, total request count, sum of defect severities. "
                "Example: sum_field(entity_type='coverage_data', field='lines_covered') → 828. "
                "Example: sum_field(entity_type='coverage_data', field='lines_total') → 884. "
                "Then call calculate(expression='828/884*100') for overall coverage %."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "entity_type": {
                        "type": "string",
                        "enum": ["test_cases", "defects", "performance_metrics", "coverage_data", "security_issues", "lint_issues"],
                        "description": "Which entity type to sum over.",
                    },
                    "field": {
                        "type": "string",
                        "description": "Which numerical field to sum, e.g. 'lines_covered', 'lines_total', 'request_count', 'failure_count'.",
                    },
                },
                "required": ["entity_type", "field"],
            },
        },
    },
]


class DataTools:
    """
    Provides calculator + counter tools to the Writer.

    Key design: does NOT pre-compute derived values (percentages, rates).
    The Writer decides what to calculate, and calls these functions to
    get exact results. This works with ANY test artifact format — the
    raw data flows through MaterialIndex, the Writer reads it from context,
    and uses these tools for arithmetic.
    """

    def __init__(self, material_index: MaterialIndex):
        self.mi = material_index

    def call(self, function_name: str, arguments: dict[str, Any]) -> str:
        """Execute a tool function and return JSON result."""
        fn = getattr(self, f"_tool_{function_name}", None)
        if fn is None:
            return json.dumps({"error": f"Unknown function: {function_name}"})
        try:
            result = fn(arguments)
            return json.dumps(result, ensure_ascii=False)
        except Exception as e:
            return json.dumps({"error": str(e)})

    # ── calculate(expression) ──────────────────────────────────────────

    def _tool_calculate(self, args: dict) -> dict:
        """
        Evaluate an arithmetic expression EXACTLY.

        Uses Python's eval() in a restricted namespace (only arithmetic
        operators). The Writer should pass a safe expression like
        '(68/81)*100' and receive the exact numeric result.

        Returns:
            {"expression": "<input>", "result": <float or int>}
        """
        expr = args.get("expression", "")
        if not expr:
            return {"error": "No expression provided"}

        # Restrict to safe arithmetic only
        allowed = set("0123456789+-*/().% ")
        if not all(c in allowed for c in expr):
            return {"error": f"Expression contains disallowed characters: {expr}"}

        try:
            result = eval(expr, {"__builtins__": {}}, {})
            return {"expression": expr, "result": result}
        except Exception as e:
            return {"error": f"Calculation failed: {e}", "expression": expr}

    # ── count_by_field(entity_type, field) ──────────────────────────────

    def _tool_count_by_field(self, args: dict) -> dict:
        """
        Count entities grouped by a field value.

        The Writer uses this instead of manually counting values from
        context. Returns exact counts grouped by the specified field.

        Args:
            entity_type: "test_cases" | "defects" | "performance_metrics" | ...
            field: Field name to group by, e.g. "status", "severity", "component"

        Returns:
            {"entity_type": "...", "field": "...", "total": N, "groups": {...}}
        """
        entity_type = args.get("entity_type", "")
        field = args.get("field", "")

        entities = getattr(self.mi, entity_type, None)
        if entities is None:
            return {"error": f"Unknown entity type: {entity_type}"}

        groups: dict[str, int] = {}
        for e in entities:
            # Get the field value — handle both dataclass attrs and dicts
            if hasattr(e, field):
                val = getattr(e, field)
            elif isinstance(e, dict) and field in e:
                val = e[field]
            else:
                val = "unknown"

            # If the value is an enum, get its .value
            if hasattr(val, 'value'):
                val = val.value

            key = str(val)
            groups[key] = groups.get(key, 0) + 1

        return {
            "entity_type": entity_type,
            "field": field,
            "total": len(entities),
            "groups": groups,
        }

    # ── sum_field(entity_type, field) ────────────────────────────────

    def _tool_sum_field(self, args: dict) -> dict:
        """
        Sum a numerical field across all entities.

        Args:
            entity_type: "coverage_data" | "performance_metrics" | ...
            field: Numerical field name, e.g. "lines_covered", "request_count"

        Returns:
            {"entity_type": "...", "field": "...", "sum": <total>}
        """
        entity_type = args.get("entity_type", "")
        field = args.get("field", "")

        entities = getattr(self.mi, entity_type, None)
        if entities is None:
            return {"error": f"Unknown entity type: {entity_type}"}

        total = 0.0
        for e in entities:
            if hasattr(e, field):
                val = getattr(e, field)
            elif isinstance(e, dict) and field in e:
                val = e[field]
            else:
                continue
            try:
                total += float(val)
            except (TypeError, ValueError):
                continue

        return {
            "entity_type": entity_type,
            "field": field,
            "count": len(entities),
            "sum": total,
        }
