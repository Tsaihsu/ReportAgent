"""
Logging system for ReportAgent experiments.

Records:
- Agent state transitions
- LLM API calls with full prompts/responses and token counts
- Inter-agent communication
- Validation results
- Experiment metadata
"""

from __future__ import annotations

import json
import logging
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Optional

from .types import AgentTransition, ExperimentRun, LLMCallRecord


class ReportAgentLogger:
    """Multi-level logger for experiment runs."""

    def __init__(
        self,
        run_dir: Path,
        experiment_name: str,
        console_level: str = "INFO",
        file_level: str = "DEBUG",
    ):
        self.run_dir = Path(run_dir)
        self.experiment_name = experiment_name

        # Create log directories
        self.logs_dir = self.run_dir / "logs"
        self.traces_dir = self.run_dir / "traces"
        self.prompts_dir = self.run_dir / "prompts"
        self.outputs_dir = self.run_dir / "outputs"
        self.metrics_dir = self.run_dir / "metrics"

        for d in [self.logs_dir, self.traces_dir, self.prompts_dir,
                   self.outputs_dir, self.metrics_dir]:
            d.mkdir(parents=True, exist_ok=True)

        # Setup Python logger
        self._logger = logging.getLogger(f"reportagent.{experiment_name}")
        self._logger.setLevel(logging.DEBUG)
        self._logger.handlers.clear()

        # Console handler
        ch = logging.StreamHandler(sys.stdout)
        ch.setLevel(getattr(logging, console_level.upper(), logging.INFO))
        ch.setFormatter(logging.Formatter(
            "%(asctime)s | %(levelname)-8s | %(name)-30s | %(message)s",
            datefmt="%H:%M:%S"
        ))
        self._logger.addHandler(ch)

        # File handler - main log
        fh = logging.FileHandler(self.logs_dir / "experiment.log", encoding="utf-8")
        fh.setLevel(getattr(logging, file_level.upper(), logging.DEBUG))
        fh.setFormatter(logging.Formatter(
            "%(asctime)s | %(levelname)-8s | %(name)-30s | %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S"
        ))
        self._logger.addHandler(fh)

        # Structured log files
        self._transition_log = self.logs_dir / "transitions.jsonl"
        self._llm_call_log = self.logs_dir / "llm_calls.jsonl"
        self._token_log = self.logs_dir / "token_usage.jsonl"
        self._error_log = self.logs_dir / "errors.jsonl"

        self._transition_count = 0
        self._llm_call_count = 0

    @property
    def logger(self) -> logging.Logger:
        return self._logger

    # ── Agent Transitions ─────────────────────────────────────────────────

    def log_transition(self, transition: AgentTransition):
        """Record an agent state transition."""
        self._transition_count += 1
        transition.transition_id = f"T{self._transition_count:05d}"

        # Write to structured log
        with open(self._transition_log, "a", encoding="utf-8") as f:
            f.write(json.dumps({
                "transition_id": transition.transition_id,
                "from_agent": transition.from_agent,
                "to_agent": transition.to_agent,
                "from_state": transition.from_state.value,
                "to_state": transition.to_state.value,
                "timestamp": transition.timestamp,
                "input_summary": transition.input_summary[:500],
                "output_summary": transition.output_summary[:500],
            }, ensure_ascii=False) + "\n")

        # Console log
        self._logger.info(
            f"TRANSITION [{transition.from_agent}] → [{transition.to_agent}] "
            f"({transition.from_state.value} → {transition.to_state.value})"
        )

    # ── LLM Calls ─────────────────────────────────────────────────────────

    def log_llm_call(self, record: LLMCallRecord):
        """Record a complete LLM API call."""
        self._llm_call_count += 1
        record.call_id = f"C{self._llm_call_count:05d}"

        # Save prompts if configured
        prompt_file = self.prompts_dir / f"{record.call_id}_{record.agent_name}_{record.purpose}.json"
        with open(prompt_file, "w", encoding="utf-8") as f:
            json.dump({
                "call_id": record.call_id,
                "agent": record.agent_name,
                "purpose": record.purpose,
                "model": record.model,
                "provider": record.provider,
                "timestamp": record.timestamp,
                "system_prompt": record.system_prompt,
                "user_prompt": record.user_prompt,
                "response": record.response,
                "input_tokens": record.input_tokens,
                "output_tokens": record.output_tokens,
                "total_tokens": record.total_tokens,
                "duration_ms": record.duration_ms,
                "tool_calls": record.tool_calls,
                "rounds": record.rounds,
                "error": record.error,
            }, f, ensure_ascii=False, indent=2)

        # Structured log
        with open(self._llm_call_log, "a", encoding="utf-8") as f:
            f.write(json.dumps({
                "call_id": record.call_id,
                "agent": record.agent_name,
                "purpose": record.purpose,
                "model": record.model,
                "provider": record.provider,
                "input_tokens": record.input_tokens,
                "output_tokens": record.output_tokens,
                "total_tokens": record.total_tokens,
                "duration_ms": record.duration_ms,
                "error": record.error,
            }, ensure_ascii=False) + "\n")

        # Token log
        with open(self._token_log, "a", encoding="utf-8") as f:
            f.write(json.dumps({
                "call_id": record.call_id,
                "agent": record.agent_name,
                "purpose": record.purpose,
                "input_tokens": record.input_tokens,
                "output_tokens": record.output_tokens,
                "total_tokens": record.total_tokens,
            }) + "\n")

        # Console
        self._logger.info(
            f"LLM CALL [{record.agent_name}] {record.purpose} | "
            f"model={record.model} | tokens: {record.input_tokens}+{record.output_tokens}={record.total_tokens} | "
            f"{record.duration_ms:.0f}ms"
        )
        if record.error:
            self._logger.error(f"LLM CALL ERROR [{record.agent_name}]: {record.error}")

    # ── Section Outputs ───────────────────────────────────────────────────

    def log_section_output(self, section_id: str, content: str, iteration: int,
                           approved: bool, issues: list = None):
        """Save generated section content."""
        status = "approved" if approved else "rejected"
        filename = f"{section_id}_iter{iteration}_{status}.md"
        filepath = self.outputs_dir / filename
        with open(filepath, "w", encoding="utf-8") as f:
            f.write(content)

    def log_final_report(self, report, filename: str = "final_report.md"):
        """Save the final assembled report."""
        filepath = self.outputs_dir / filename
        with open(filepath, "w", encoding="utf-8") as f:
            f.write(report.body if hasattr(report, 'body') else str(report))
        self._logger.info(f"Final report saved to {filepath}")

    # ── Evaluation Results ───────────────────────────────────────────────

    def log_evaluation(self, scores: dict, filename: str = "evaluation_scores.json"):
        """Save evaluation scores."""
        filepath = self.metrics_dir / filename
        with open(filepath, "w", encoding="utf-8") as f:
            json.dump(scores, f, ensure_ascii=False, indent=2)
        self._logger.info(f"Evaluation scores: {json.dumps(scores, ensure_ascii=False)}")

    # ── Experiment Run Summary ────────────────────────────────────────────

    def log_run_summary(self, run: ExperimentRun):
        """Write a run summary."""
        summary = {
            "run_id": run.run_id,
            "experiment_name": run.experiment_name,
            "variant": run.variant,
            "project_name": run.project_name,
            "start_time": run.start_time,
            "end_time": run.end_time,
            "duration_seconds": (
                (datetime.fromisoformat(run.end_time) - datetime.fromisoformat(run.start_time)).total_seconds()
                if run.end_time else None
            ),
            "total_llm_calls": len(run.llm_calls),
            "total_agent_transitions": len(run.agent_transitions),
            "token_usage": {
                "total_input": run.total_input_tokens(),
                "total_output": run.total_output_tokens(),
                "total": run.total_tokens(),
                "by_agent": run.tokens_by_agent(),
            },
            "evaluation_scores": run.evaluation_scores,
            "metadata": run.metadata,
        }
        filepath = self.metrics_dir / "run_summary.json"
        with open(filepath, "w", encoding="utf-8") as f:
            json.dump(summary, f, ensure_ascii=False, indent=2)
        self._logger.info(f"Run summary saved to {filepath}")

    # ── Error Logging ─────────────────────────────────────────────────────

    def log_error(self, agent_name: str, error: Exception, context: str = ""):
        """Log an error with context."""
        error_record = {
            "timestamp": datetime.now().isoformat(),
            "agent": agent_name,
            "error_type": type(error).__name__,
            "error_message": str(error),
            "context": context,
        }
        with open(self._error_log, "a", encoding="utf-8") as f:
            f.write(json.dumps(error_record, ensure_ascii=False) + "\n")
        self._logger.error(f"ERROR [{agent_name}]: {error} | context: {context}")
