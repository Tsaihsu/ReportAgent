"""
Adaptive context management for the Orchestrator.

Monitors total context size and applies targeted truncation when
the threshold is exceeded, preserving structural integrity.
"""

from __future__ import annotations

import re
from typing import Optional


class AdaptiveContextManager:
    """
    Manages context size for Writer prompts.

    When the total token count exceeds the configured threshold,
    applies targeted truncation: identifies the largest sections
    in the structured context and trims from their ends while
    preserving section labels and introductory content.
    """

    def __init__(self, max_tokens: int = 900000, threshold_ratio: float = 0.8):
        """
        Args:
            max_tokens: Maximum tokens in the model's context window
            threshold_ratio: Ratio of max_tokens at which truncation triggers
        """
        self.max_tokens = max_tokens
        self.threshold = int(max_tokens * threshold_ratio)

    def should_truncate(self, estimated_tokens: int) -> bool:
        """Check if truncation is needed."""
        return estimated_tokens > self.threshold

    def estimate_tokens(self, text: str) -> int:
        """Rough token estimation (~4 chars = 1 token)."""
        return len(text) // 4

    def estimate_total_tokens(
        self,
        system_prompt: str,
        writing_plan: str,
        structured_context: str,
        previous_sections: str,
    ) -> int:
        """Estimate total tokens for a Writer prompt."""
        total = (
            self.estimate_tokens(system_prompt) +
            self.estimate_tokens(writing_plan) +
            self.estimate_tokens(structured_context) +
            self.estimate_tokens(previous_sections)
        )
        return total

    def truncate_context(self, structured_context: str, target_tokens: int | None = None) -> tuple[str, list[str]]:
        """
        Apply targeted truncation to the structured context.

        Strategy:
        1. Parse the context into labeled sections
        2. Identify the largest sections
        3. Trim from the end of the largest sections
        4. Preserve section labels and introductory sentences

        Returns (truncated_context, truncated_sections)
        """
        if target_tokens is None:
            target_tokens = self.threshold

        current_tokens = self.estimate_tokens(structured_context)
        if current_tokens <= target_tokens:
            return structured_context, []

        # Parse sections (marked by "## Section:" or "###" headers)
        sections = self._parse_sections(structured_context)
        if len(sections) <= 1:
            # Can't meaningfully parse sections; apply naive truncation
            truncation_point = target_tokens * 4
            truncated = structured_context[:truncation_point] + "\n\n[Content truncated due to context limits]"
            return truncated, ["<entire_context>"]

        # Sort sections by size (largest first)
        sorted_sections = sorted(sections.items(), key=lambda x: len(x[1]), reverse=True)

        # Calculate how many tokens to remove
        tokens_to_remove = current_tokens - target_tokens
        truncated_sections = []

        for section_name, section_content in sorted_sections:
            if tokens_to_remove <= 0:
                break

            section_tokens = self.estimate_tokens(section_content)
            if section_tokens < 200:  # Don't truncate small sections
                continue

            # Keep the first ~40% and truncate the rest
            keep_chars = int(len(section_content) * 0.4)
            truncated_content = (
                section_content[:keep_chars] +
                f"\n\n[... {section_name} truncated: {section_tokens - self.estimate_tokens(section_content[:keep_chars])} tokens removed ...]"
            )
            sections[section_name] = truncated_content
            truncated_sections.append(section_name)
            tokens_to_remove -= (section_tokens - self.estimate_tokens(truncated_content))

        # Reassemble
        result_parts = []
        for name, content in sections.items():
            result_parts.append(f"## {name}\n{content}")

        return "\n\n".join(result_parts), truncated_sections

    def _parse_sections(self, text: str) -> dict[str, str]:
        """Parse context text into named sections based on headers."""
        sections: dict[str, str] = {}
        current_section = "<preamble>"
        current_content: list[str] = []

        for line in text.split("\n"):
            # Match section headers
            header_match = re.match(r'^#{2,3}\s+(.+?)(?:\s*:\s*)?$', line)
            if header_match:
                if current_content:
                    sections[current_section] = "\n".join(current_content)
                current_section = header_match.group(1).strip()
                current_content = []
            else:
                current_content.append(line)

        if current_content:
            sections[current_section] = "\n".join(current_content)

        return sections

    def create_truncation_note(self, truncated_sections: list[str]) -> str:
        """Create a note for the Writer about truncated sections."""
        if not truncated_sections:
            return ""
        sections_str = ", ".join(truncated_sections)
        return (
            f"\n\n[Note: The following context sections were truncated due to model context limits: "
            f"{sections_str}. Content in these sections beyond the initial ~40% was removed. "
            f"If you find you lack sufficient detail to write about these topics, "
            f"please flag the gap explicitly in the text rather than fabricating content.]"
        )
