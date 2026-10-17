"""
Export module: converts FinalReport to various output formats.

Supported formats:
  - Markdown (.md)
  - Microsoft Word (.docx)
"""

from .word_exporter import WordExporter

__all__ = ["WordExporter"]
