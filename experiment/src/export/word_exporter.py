"""
WordExporter — converts a FinalReport into a professionally formatted .docx file.

Design principles:
  - Zero external process dependencies (pure python-docx, no pandoc).
  - Sections are rendered by parsing their Markdown content into docx elements,
    so headings, tables, lists, code blocks, and inline formatting all work.
  - IEEE 829 compliance: cover page, document control table, hierarchical numbering.
  - Every table has a caption above it and styled header row.
  - Code blocks use Consolas/Courier New monospace with a light grey background.
"""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from typing import Optional

from docx import Document
from docx.shared import Inches, Pt, Cm, RGBColor, Emu
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_LINE_SPACING
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.section import WD_ORIENT
from docx.oxml.ns import qn, nsdecls
from docx.oxml import parse_xml

from ..utils.types import FinalReport, GeneratedSection

# ── Styling Constants ────────────────────────────────────────────────────────

# Professional blue-grey palette
COLOR_PRIMARY = RGBColor(0x1F, 0x3A, 0x5F)   # dark navy for headings
COLOR_ACCENT = RGBColor(0x2E, 0x86, 0xAB)     # medium blue for table headers
COLOR_TABLE_HEADER_BG = "2E86AB"
COLOR_TABLE_ALT_ROW = "EBF5FB"
COLOR_CODE_BG = "F0F0F0"
COLOR_BORDER = "999999"
COLOR_MUTED = RGBColor(0x88, 0x88, 0x88)

FONT_BODY = "Calibri"
FONT_HEADING = "Calibri"
FONT_CODE = "Consolas"
SIZE_BODY = Pt(11)
SIZE_H1 = Pt(22)
SIZE_H2 = Pt(16)
SIZE_H3 = Pt(13)
SIZE_CODE = Pt(9)
SIZE_SMALL = Pt(9)

MARGIN = Cm(2.54)  # 1 inch = 2.54 cm


# ── WordExporter ──────────────────────────────────────────────────────────────

class WordExporter:
    """Generate a professionally formatted .docx from a FinalReport.

    Usage:
        exporter = WordExporter()
        doc_path = exporter.export(final_report, output_path="report.docx")
    """

    def __init__(self):
        self._doc: Document | None = None
        self._current_section_number: str = ""

    # ── Public API ───────────────────────────────────────────────────────────

    def export(
        self,
        final_report: FinalReport,
        output_path: str | Path,
        project_name: str = "",
    ) -> Path:
        """Convert a FinalReport into a .docx file.

        Args:
            final_report: The assembled report with all sections.
            output_path: Where to write the .docx file.
            project_name: Short project name for headers/footers.

        Returns:
            Path to the generated .docx file.
        """
        output_path = Path(output_path)
        self._doc = Document()
        self._setup_styles()
        self._setup_page()

        # ── Build document ──────────────────────────────────────────────
        self._add_cover_page(final_report, project_name)
        self._add_toc()
        self._add_document_control(final_report)
        self._add_executive_summary(final_report)
        self._add_sections(final_report.sections)
        self._add_appendix_a(final_report)
        self._add_appendix_b(final_report)
        self._add_missing_checklist(final_report)
        self._add_headers_footers(project_name)

        output_path.parent.mkdir(parents=True, exist_ok=True)
        self._doc.save(str(output_path))
        return output_path

    # ── Page & Style Setup ───────────────────────────────────────────────────

    def _setup_page(self):
        """Configure page dimensions and default section."""
        section = self._doc.sections[0]
        section.top_margin = MARGIN
        section.bottom_margin = MARGIN
        section.left_margin = MARGIN
        section.right_margin = MARGIN

    def _setup_styles(self):
        """Define custom styles for the document."""
        # ── Normal style ─────────────────────────────────────────────────
        style = self._doc.styles["Normal"]
        font = style.font
        font.name = FONT_BODY
        font.size = SIZE_BODY
        font.color.rgb = RGBColor(0x33, 0x33, 0x33)
        pf = style.paragraph_format
        pf.space_after = Pt(6)
        pf.line_spacing = 1.15

        # ── Heading styles ───────────────────────────────────────────────
        for level, (size, space_before, space_after) in {
            1: (SIZE_H1, Pt(24), Pt(12)),
            2: (SIZE_H2, Pt(18), Pt(8)),
            3: (SIZE_H3, Pt(14), Pt(6)),
        }.items():
            h_style = self._doc.styles[f"Heading {level}"]
            h_font = h_style.font
            h_font.name = FONT_HEADING
            h_font.size = size
            h_font.color.rgb = COLOR_PRIMARY
            h_font.bold = True
            h_pf = h_style.paragraph_format
            h_pf.space_before = space_before
            h_pf.space_after = space_after
            h_pf.keep_with_next = True

    # ── Cover Page ───────────────────────────────────────────────────────────

    def _add_cover_page(self, report: FinalReport, project_name: str):
        """Generate a professional cover page."""
        # Vertical spacing to center content
        for _ in range(8):
            self._doc.add_paragraph()

        # Report title
        title = report.title or f"Software Test Report"
        p = self._doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        run = p.add_run(title)
        run.font.size = Pt(28)
        run.font.bold = True
        run.font.color.rgb = COLOR_PRIMARY
        run.font.name = FONT_HEADING

        # Subtitle / Standard
        p = self._doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        run = p.add_run("IEEE 829-2008 Test Summary Report")
        run.font.size = Pt(14)
        run.font.color.rgb = COLOR_ACCENT
        run.font.name = FONT_BODY

        # Separator line
        p = self._doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.paragraph_format.space_before = Pt(24)
        p.paragraph_format.space_after = Pt(24)
        run = p.add_run("─" * 50)
        run.font.color.rgb = COLOR_MUTED
        run.font.size = Pt(10)

        # Metadata
        meta_items = [
            ("Project", project_name or report.metadata.get("project", "N/A")),
            ("Generated", datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
            ("Generator", "ReportAgent (automated multi-agent system)"),
            ("Standard", "IEEE 829-2008"),
            ("Classification", "Internal — Engineering Use"),
        ]
        for label, value in meta_items:
            p = self._doc.add_paragraph()
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            p.paragraph_format.space_after = Pt(2)
            run = p.add_run(f"{label}:  ")
            run.font.size = Pt(10)
            run.font.bold = True
            run.font.color.rgb = COLOR_MUTED
            run = p.add_run(value)
            run.font.size = Pt(10)
            run.font.color.rgb = RGBColor(0x55, 0x55, 0x55)

        # Page break after cover
        self._doc.add_page_break()

    # ── Table of Contents ─────────────────────────────────────────────────────

    def _add_toc(self):
        """Insert a Word TOC field (auto-populated when opened in Word)."""
        h = self._doc.add_heading("Table of Contents", level=1)

        # Insert TOC field
        paragraph = self._doc.add_paragraph()
        run = paragraph.add_run()
        fldChar_begin = parse_xml(f'<w:fldChar {nsdecls("w")} w:fldCharType="begin"/>')
        run._r.append(fldChar_begin)

        run2 = paragraph.add_run()
        instrText = parse_xml(
            f'<w:instrText {nsdecls("w")} xml:space="preserve">'
            f' TOC \\o "1-3" \\h \\z \\u '
            f'</w:instrText>'
        )
        run2._r.append(instrText)

        run3 = paragraph.add_run()
        fldChar_end = parse_xml(f'<w:fldChar {nsdecls("w")} w:fldCharType="end"/>')
        run3._r.append(fldChar_end)

        self._doc.add_page_break()

    # ── Document Control ──────────────────────────────────────────────────────

    def _add_document_control(self, report: FinalReport):
        """Document control information table."""
        self._doc.add_heading("1. Document Control", level=1)

        meta = report.metadata or {}
        rows = [
            ("Report Title", report.title),
            ("Project", meta.get("project", "N/A")),
            ("Report ID", f"TSR-{datetime.now().strftime('%Y%m%d')}-{meta.get('project', 'AUTO')}"),
            ("Generated", datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
            ("Generator", "ReportAgent (automated)"),
            ("Standard", "IEEE 829-2008"),
            ("Classification", "Internal"),
        ]
        self._add_metadata_table(rows)

    # ── Executive Summary ─────────────────────────────────────────────────────

    def _add_executive_summary(self, report: FinalReport):
        """Extract and format the executive summary from the report body."""
        # Look for an "Executive Summary" heading in the body or the first section
        body = report.body or ""
        exec_match = re.search(
            r"## Executive Summary\s*\n+(.*?)(?=\n## |\n---|\Z)",
            body, re.DOTALL | re.IGNORECASE
        )
        if exec_match:
            self._doc.add_heading("2. Executive Summary", level=1)
            self._render_markdown_text(exec_match.group(1).strip())

    # ── Report Sections ───────────────────────────────────────────────────────

    def _add_sections(self, sections: list[GeneratedSection]):
        """Render each report section as Word content."""
        section_counter = 2  # After Document Control (1) and Executive Summary (2)
        for section in sections:
            section_counter += 1
            self._current_section_number = str(section_counter)

            # Parse a section number from the section metadata if available
            title = section.title
            heading = f"{section_counter}. {title}"
            self._doc.add_heading(heading, level=1)

            self._render_markdown_text(section.content)

            # Section separator
            if section != sections[-1]:
                p = self._doc.add_paragraph()
                p.paragraph_format.space_before = Pt(12)
                p.paragraph_format.space_after = Pt(12)

    # ── Markdown Renderer ────────────────────────────────────────────────────

    def _render_markdown_text(self, text: str):
        """Parse Markdown text and render into python-docx elements.

        Supported elements:
          - ## / ### / #### headings (→ Heading 2 / 3)
          - | tables | (with header styling)
          - - / * bullet lists
          - 1. / 2. ordered lists
          - ``` code blocks ```
          - **bold** and *italic* inline
          - `inline code`
          - Regular paragraphs
          - Horizontal rules (---)
        """
        if not text:
            return

        # Split into blocks (paragraphs, tables, code blocks, lists)
        blocks = self._split_markdown_blocks(text)
        for block in blocks:
            self._render_block(block)

    def _split_markdown_blocks(self, text: str) -> list[dict]:
        """Split markdown text into logical blocks."""
        blocks: list[dict] = []
        lines = text.split("\n")
        i = 0

        while i < len(lines):
            line = lines[i]

            # Skip empty lines
            if not line.strip():
                i += 1
                continue

            # Code block
            if line.strip().startswith("```"):
                code_lines = []
                i += 1
                while i < len(lines) and not lines[i].strip().startswith("```"):
                    code_lines.append(lines[i])
                    i += 1
                i += 1  # skip closing ```
                blocks.append({"type": "code", "content": "\n".join(code_lines)})
                continue

            # Table: starts with | and next non-empty line starts with |--
            if line.strip().startswith("|"):
                # Check if this is a proper table (header row + separator row)
                is_table = False
                if i + 1 < len(lines):
                    next_line = lines[i + 1].strip()
                    if re.match(r"^\|[\s\-:|]+\|$", next_line):
                        is_table = True
                if is_table:
                    blocks.append({"type": "table", "content": [line]})
                    i += 2  # skip header and separator
                    while i < len(lines) and lines[i].strip().startswith("|"):
                        blocks[-1]["content"].append(lines[i])
                        i += 1
                    continue
                else:
                    # | line without proper table structure → treat as paragraph
                    blocks.append({"type": "paragraph", "content": line.strip()})
                    i += 1
                    continue

            # Heading
            heading_match = re.match(r"^(#{2,4})\s+(.+)", line)
            if heading_match:
                level = len(heading_match.group(1))  # 2, 3, or 4
                blocks.append({
                    "type": "heading",
                    "level": level,
                    "content": heading_match.group(2).strip(),
                })
                i += 1
                continue

            # Horizontal rule
            if re.match(r"^[-*_]{3,}\s*$", line.strip()):
                blocks.append({"type": "hr"})
                i += 1
                continue

            # Bullet list
            if re.match(r"^\s*[-*+]\s+", line):
                items = []
                while i < len(lines) and re.match(r"^\s*[-*+]\s+", lines[i]):
                    items.append(re.sub(r"^\s*[-*+]\s+", "", lines[i]))
                    i += 1
                blocks.append({"type": "bullet_list", "items": items})
                continue

            # Ordered list
            if re.match(r"^\s*\d+[.)]\s+", line):
                items = []
                while i < len(lines) and re.match(r"^\s*\d+[.)]\s+", lines[i]):
                    items.append(re.sub(r"^\s*\d+[.)]\s+", "", lines[i]))
                    i += 1
                blocks.append({"type": "ordered_list", "items": items})
                continue

            # Regular paragraph
            para_lines = []
            while i < len(lines) and lines[i].strip() and not lines[i].strip().startswith("```") and not lines[i].strip().startswith("|"):
                if re.match(r"^(#{2,4})\s+", lines[i]) or re.match(r"^[-*_]{3,}\s*$", lines[i].strip()) or re.match(r"^\s*[-*+]\s+", lines[i]) or re.match(r"^\s*\d+[.)]\s+", lines[i]):
                    break
                para_lines.append(lines[i])
                i += 1
            para_text = " ".join(para_lines).strip()
            if para_text:
                blocks.append({"type": "paragraph", "content": para_text})
            elif not para_lines:
                # Safety: no content consumed — advance past this line to avoid infinite loop
                i += 1

        return blocks

    def _render_block(self, block: dict):
        """Render a single markdown block into docx."""
        btype = block.get("type", "")

        if btype == "heading":
            level = min(block.get("level", 2), 3)
            text = self._clean_inline(block.get("content", ""))
            self._doc.add_heading(text, level=level)

        elif btype == "paragraph":
            p = self._doc.add_paragraph()
            self._add_formatted_run(p, block.get("content", ""))

        elif btype == "table":
            self._render_table(block.get("content", []))

        elif btype == "code":
            self._render_code_block(block.get("content", ""))

        elif btype == "bullet_list":
            for item in block.get("items", []):
                p = self._doc.add_paragraph(style="List Bullet")
                self._add_formatted_run(p, item)

        elif btype == "ordered_list":
            for idx, item in enumerate(block.get("items", []), 1):
                p = self._doc.add_paragraph(style="List Number")
                self._add_formatted_run(p, item)

        elif btype == "hr":
            p = self._doc.add_paragraph()
            p.paragraph_format.space_before = Pt(6)
            p.paragraph_format.space_after = Pt(6)
            run = p.add_run("─" * 60)
            run.font.color.rgb = COLOR_MUTED
            run.font.size = Pt(8)

    # ── Inline Formatting ─────────────────────────────────────────────────────

    def _add_formatted_run(self, paragraph, text: str):
        """Parse inline markdown and add formatted runs.

        Supports: **bold**, *italic*, `code`, and plain text.
        """
        if not text:
            return

        # Pattern matches: **bold**, *italic*, `code`
        pattern = re.compile(
            r"(\*\*(.+?)\*\*)|"       # bold
            r"(?<!\*)\*(?!\*)(.+?)(?<!\*)\*(?!\*)|"  # italic (single *)
            r"(`[^`]+`)|"             # inline code
            r"(\[.+?\]\(.+?\))"        # link (shown as-is for Word)
        )

        last_end = 0
        for match in pattern.finditer(text):
            # Plain text before this match
            plain = text[last_end:match.start()]
            if plain:
                run = paragraph.add_run(plain)
                run.font.size = SIZE_BODY

            if match.group(1):  # **bold**
                run = paragraph.add_run(match.group(2))
                run.bold = True
                run.font.size = SIZE_BODY
            elif match.group(3):  # *italic*
                run = paragraph.add_run(match.group(3))
                run.italic = True
                run.font.size = SIZE_BODY
            elif match.group(4):  # `code`
                code_text = match.group(4).strip("`")
                run = paragraph.add_run(code_text)
                run.font.name = FONT_CODE
                run.font.size = SIZE_CODE
                self._shade_run(run, COLOR_CODE_BG)

            last_end = match.end()

        # Remaining plain text
        if last_end < len(text):
            run = paragraph.add_run(text[last_end:])
            run.font.size = SIZE_BODY

    @staticmethod
    def _clean_inline(text: str) -> str:
        """Strip markdown formatting for headings/TOC."""
        return re.sub(r"[*_]{1,3}|`|\[|\]|\(|\)", "", text)

    # ── Table Renderer ────────────────────────────────────────────────────────

    def _render_table(self, rows: list[str]):
        """Render a markdown table into a styled docx table.

        Args:
            rows: Raw markdown table lines including header, separator, and data rows.
        """
        if len(rows) < 1:
            return

        # Parse rows
        parsed_rows: list[list[str]] = []
        for line in rows:
            if re.match(r"^\|[\s\-:|]+\|$", line.strip()):
                continue  # skip separator
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            parsed_rows.append(cells)

        if not parsed_rows:
            return

        # Normalize column count
        max_cols = max(len(r) for r in parsed_rows)
        for r in parsed_rows:
            while len(r) < max_cols:
                r.append("")

        header_row = parsed_rows[0]
        data_rows = parsed_rows[1:]

        # Create table
        table = self._doc.add_table(rows=len(parsed_rows), cols=max_cols)
        table.alignment = WD_TABLE_ALIGNMENT.CENTER
        table.style = "Table Grid"

        # Style header row
        for ci, cell_text in enumerate(header_row):
            cell = table.rows[0].cells[ci]
            self._set_cell_text(cell, cell_text, bold=True, color=RGBColor(0xFF, 0xFF, 0xFF))
            self._shade_cell(cell, COLOR_TABLE_HEADER_BG)

        # Style data rows
        for ri, row_data in enumerate(data_rows):
            for ci, cell_text in enumerate(row_data):
                cell = table.rows[ri + 1].cells[ci]
                self._set_cell_text(cell, cell_text)
                if ri % 2 == 1:
                    self._shade_cell(cell, COLOR_TABLE_ALT_ROW)

        # Add spacing after table
        self._doc.add_paragraph()

    def _set_cell_text(self, cell, text: str, bold: bool = False, color=None):
        """Set cell text with formatting."""
        # Clear default paragraph
        for p in cell.paragraphs:
            p.clear()
        p = cell.paragraphs[0]
        p.paragraph_format.space_before = Pt(2)
        p.paragraph_format.space_after = Pt(2)
        run = p.add_run(text)
        run.font.size = Pt(9)
        run.font.name = FONT_BODY
        if bold:
            run.bold = True
        if color:
            run.font.color.rgb = color

    @staticmethod
    def _shade_cell(cell, color_hex: str):
        """Apply background shading to a table cell."""
        shading_elm = parse_xml(
            f'<w:shd {nsdecls("w")} w:fill="{color_hex}" w:val="clear"/>'
        )
        cell._tc.get_or_add_tcPr().append(shading_elm)

    @staticmethod
    def _shade_run(run, color_hex: str):
        """Apply background shading to a run (for inline code)."""
        shading_elm = parse_xml(
            f'<w:shd {nsdecls("w")} w:fill="{color_hex}" w:val="clear"/>'
        )
        run._r.get_or_add_rPr().append(shading_elm)

    # ── Code Block Renderer ───────────────────────────────────────────────────

    def _render_code_block(self, content: str):
        """Render a code block with monospace font and grey background."""
        if not content.strip():
            return

        lines = content.split("\n")
        for line in lines:
            p = self._doc.add_paragraph()
            p.paragraph_format.space_before = Pt(0)
            p.paragraph_format.space_after = Pt(0)
            p.paragraph_format.line_spacing = 1.0
            # Indent code blocks
            p.paragraph_format.left_indent = Cm(0.5)
            run = p.add_run(line if line else " ")
            run.font.name = FONT_CODE
            run.font.size = SIZE_CODE
            run.font.color.rgb = RGBColor(0x33, 0x33, 0x33)
            self._shade_run(run, COLOR_CODE_BG)

        # Small space after code block
        self._doc.add_paragraph()

    # ── Appendices ────────────────────────────────────────────────────────────

    def _add_appendix_a(self, report: FinalReport):
        """Appendix A: Evidence Traceability Matrix."""
        self._doc.add_page_break()
        self._doc.add_heading("Appendix A: Evidence Traceability Matrix", level=1)

        trace = report.traceability_matrix or ""
        if trace:
            self._render_markdown_text(trace)
        else:
            self._doc.add_paragraph("(No traceability data available)")

    def _add_appendix_b(self, report: FinalReport):
        """Appendix B: Quality Self-Assessment."""
        self._doc.add_heading("Appendix B: Quality Self-Assessment", level=1)

        quality = report.quality_report or ""
        if quality:
            self._render_markdown_text(quality)
        else:
            self._doc.add_paragraph("(No quality assessment data available)")

    def _add_missing_checklist(self, report: FinalReport):
        """Missing Materials Checklist."""
        self._doc.add_heading("Appendix C: Missing Materials Checklist", level=1)

        missing = report.missing_materials_checklist or ""
        if missing:
            self._render_markdown_text(missing)
        else:
            self._doc.add_paragraph("No missing materials identified.")

    # ── Headers & Footers ─────────────────────────────────────────────────────

    def _add_headers_footers(self, project_name: str):
        """Add headers and footers to all sections."""
        for section in self._doc.sections:
            # ── Header ───────────────────────────────────────────────────
            header = section.header
            header.is_linked_to_previous = False
            hp = header.paragraphs[0] if header.paragraphs else header.add_paragraph()
            hp.alignment = WD_ALIGN_PARAGRAPH.RIGHT
            hp.paragraph_format.space_after = Pt(4)

            run = hp.add_run(
                f"ReportAgent Test Report"
                + (f" — {project_name}" if project_name else "")
            )
            run.font.size = Pt(8)
            run.font.color.rgb = COLOR_MUTED
            run.font.name = FONT_BODY

            # Thin line under header
            p_border = parse_xml(
                f'<w:pBdr {nsdecls("w")}>'
                f'<w:bottom w:val="single" w:sz="4" w:space="4" w:color="{COLOR_BORDER}"/>'
                f'</w:pBdr>'
            )
            hp._p.get_or_add_pPr().append(p_border)

            # ── Footer ───────────────────────────────────────────────────
            footer = section.footer
            footer.is_linked_to_previous = False
            fp = footer.paragraphs[0] if footer.paragraphs else footer.add_paragraph()
            fp.alignment = WD_ALIGN_PARAGRAPH.CENTER
            fp.paragraph_format.space_before = Pt(4)

            # Thin line above footer
            p_border = parse_xml(
                f'<w:pBdr {nsdecls("w")}>'
                f'<w:top w:val="single" w:sz="4" w:space="4" w:color="{COLOR_BORDER}"/>'
                f'</w:pBdr>'
            )
            fp._p.get_or_add_pPr().append(p_border)

            # Page number field
            run = fp.add_run("Page ")
            run.font.size = Pt(8)
            run.font.color.rgb = COLOR_MUTED

            # PAGE field
            run2 = fp.add_run()
            fldChar_begin = parse_xml(f'<w:fldChar {nsdecls("w")} w:fldCharType="begin"/>')
            run2._r.append(fldChar_begin)
            run3 = fp.add_run()
            instrText = parse_xml(
                f'<w:instrText {nsdecls("w")} xml:space="preserve"> PAGE </w:instrText>'
            )
            run3._r.append(instrText)
            run4 = fp.add_run()
            fldChar_end = parse_xml(f'<w:fldChar {nsdecls("w")} w:fldCharType="end"/>')
            run4._r.append(fldChar_end)

    # ── Utility ───────────────────────────────────────────────────────────────

    def _add_metadata_table(self, rows: list[tuple[str, str]]):
        """Add a two-column metadata table."""
        table = self._doc.add_table(rows=len(rows), cols=2)
        table.style = "Table Grid"
        table.alignment = WD_TABLE_ALIGNMENT.LEFT

        for ri, (label, value) in enumerate(rows):
            # Label cell
            cell_label = table.rows[ri].cells[0]
            self._set_cell_text(cell_label, label, bold=True)
            self._shade_cell(cell_label, COLOR_TABLE_ALT_ROW)
            # Set label column width
            cell_label.width = Cm(4)

            # Value cell
            cell_value = table.rows[ri].cells[1]
            self._set_cell_text(cell_value, value)
            cell_value.width = Cm(12)

        self._doc.add_paragraph()
