"""
Post-processing cleaner for Writer output.
Strips DSML-format tool calls leaked into content by DeepSeek.
Does NOT strip internal monologue — the model's text is trusted as-is.
"""
import re


def clean_writer_output(content: str) -> str:
    """Clean Writer output: strip DSML tool call tags, empty headings, fences."""

    _DBL = '｜｜'  # two full-width vertical bars (U+FF5C)

    # ── 1. Remove DSML-format tool call blocks ─────────────────────────
    # DeepSeek sometimes leaks: <||DSML||invoke name="...">, <||DSML||parameter>,
    # <||DSML||tool_calls>, etc.

    # Container blocks: <||DSML||invoke ...> thru </||DSML||invoke>
    content = re.sub(
        re.escape(f'<{_DBL}DSML{_DBL}invoke') + r'\b[^>]*>.*?'
        + re.escape(f'</{_DBL}DSML{_DBL}invoke>'),
        '', content, flags=re.DOTALL,
    )

    # Container blocks: <||DSML||tool_calls> thru </||DSML||tool_calls>
    content = re.sub(
        re.escape(f'<{_DBL}DSML{_DBL}tool_calls') + r'\b[^>]*>.*?'
        + re.escape(f'</{_DBL}DSML{_DBL}tool_calls>'),
        '', content, flags=re.DOTALL,
    )

    # Parameter tags (open and close)
    content = re.sub(
        rf'</?\s*{re.escape(f"{_DBL}DSML{_DBL}parameter")}\b[^>]*>',
        '', content,
    )

    # Any other DSML-prefixed tags
    content = re.sub(
        rf'</?\s*{re.escape(f"{_DBL}DSML{_DBL}")}\w+\b[^>]*/?\s*>',
        '', content,
    )

    # Bare invoke/function_call/tool_calls tags (fallback, no DSML prefix)
    content = re.sub(
        r'</?\s*(?:invoke|function_call|tool_calls)\b[^>]*/?>',
        '', content, flags=re.IGNORECASE,
    )

    # ── 2. Remove empty headings ───────────────────────────────────────
    content = re.sub(
        r'^#{2,4}\s+[^\n]+\n(?:\s*\n)+(?=#{2,4}\s|\Z)',
        '', content, flags=re.MULTILINE,
    )

    # ── 3. Strip markdown fences ───────────────────────────────────────
    content = content.strip()
    if content.startswith('```'):
        lines = content.split('\n')
        if lines[0].startswith('```'):
            lines = lines[1:]
        if lines and lines[-1].strip() == '```':
            lines = lines[:-1]
        content = '\n'.join(lines).strip()

    # ── 4. Collapse excessive blank lines ──────────────────────────────
    content = re.sub(r'\n{3,}', '\n\n', content)

    return content
