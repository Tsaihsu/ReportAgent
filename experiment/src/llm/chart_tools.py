"""
Chart generation tools for function calling.

Provides pie_chart, bar_chart, and line_chart tools so the Writer
can generate actual chart images instead of ASCII art.

All charts are saved as PNG files in the specified output directory.
"""

from __future__ import annotations

import json
import os
import matplotlib
matplotlib.use("Agg")

import matplotlib.pyplot as plt
import matplotlib.font_manager as fm
from typing import Any


# ── Font setup ────────────────────────────────────────────────────────────

def _setup_cjk_font():
    """Configure matplotlib to use a font that supports CJK characters."""
    # Priority: Microsoft YaHei > Noto Sans SC > SimHei > DejaVu Sans
    candidates = [
        "Microsoft YaHei",
        "Noto Sans SC",
        "SimHei",
        "SimSun",
        "STXihei",
        "KaiTi",
        "FangSong",
    ]
    available = {f.name for f in fm.fontManager.ttflist}
    for name in candidates:
        if name in available:
            plt.rcParams["font.family"] = "sans-serif"
            plt.rcParams["font.sans-serif"] = [name, "DejaVu Sans", "Arial Unicode MS", "Arial"]
            plt.rcParams["axes.unicode_minus"] = False
            return name
    return "DejaVu Sans"


_FONT_NAME = _setup_cjk_font()

# ── Color palette ─────────────────────────────────────────────────────────

COLORS = [
    "#4C72B0", "#DD8452", "#55A868", "#C44E52",
    "#8172B3", "#937860", "#DA8BC3", "#8C8C8C",
    "#CCB974", "#64B5CD",
]


# ── Tool Definitions ──────────────────────────────────────────────────────

CHART_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "pie_chart",
            "description": (
                "Generate a pie chart image. Use this for proportion/percentage data "
                "like defect severity distribution, test status breakdown, etc. "
                "Labels and values must be the same length. "
                "Returns the file path to the saved PNG image. "
                "Example: pie_chart(labels=['Critical','Major','Minor'], values=[3,5,2], "
                "title='Defect Severity Distribution')"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "labels": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Category labels for each pie slice.",
                    },
                    "values": {
                        "type": "array",
                        "items": {"type": "number"},
                        "description": "Numeric values for each slice (must match labels length).",
                    },
                    "title": {
                        "type": "string",
                        "description": "Chart title.",
                    },
                },
                "required": ["labels", "values", "title"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "bar_chart",
            "description": (
                "Generate a bar chart image. Use this for comparing values across "
                "categories, e.g. test counts by component, defect counts by severity, "
                "performance metrics by endpoint. "
                "Returns the file path to the saved PNG image."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "categories": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "X-axis category labels.",
                    },
                    "values": {
                        "type": "array",
                        "items": {"type": "number"},
                        "description": "Bar heights (must match categories length).",
                    },
                    "title": {
                        "type": "string",
                        "description": "Chart title.",
                    },
                    "xlabel": {
                        "type": "string",
                        "description": "X-axis label (optional).",
                    },
                    "ylabel": {
                        "type": "string",
                        "description": "Y-axis label (optional).",
                    },
                },
                "required": ["categories", "values", "title"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "line_chart",
            "description": (
                "Generate a line chart image. Use this for trend data, "
                "time-series metrics, or any sequential data. "
                "Returns the file path to the saved PNG image. "
                "Supports multiple series: pass a flat list for y_values to draw one line, "
                "or if you have multiple series, call this function multiple times "
                "(once per series)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "x_labels": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "X-axis labels (e.g. time points, categories).",
                    },
                    "y_values": {
                        "type": "array",
                        "items": {"type": "number"},
                        "description": "Y values for the line (must match x_labels length).",
                    },
                    "title": {
                        "type": "string",
                        "description": "Chart title.",
                    },
                    "xlabel": {
                        "type": "string",
                        "description": "X-axis label (optional).",
                    },
                    "ylabel": {
                        "type": "string",
                        "description": "Y-axis label (optional).",
                    },
                },
                "required": ["x_labels", "y_values", "title"],
            },
        },
    },
]


class ChartTools:
    """
    Chart generation tools for the Writer agent.

    Generates PNG chart images in the specified output directory
    and returns file paths that can be embedded in the report via
    Markdown image syntax: ![title](relative_path)
    """

    def __init__(self, output_dir: str):
        self._output_dir = output_dir
        self._chart_dir = os.path.join(output_dir, "charts")
        os.makedirs(self._chart_dir, exist_ok=True)
        self._counter = 0

    def call(self, function_name: str, arguments: dict[str, Any]) -> str:
        """Execute a chart tool and return JSON result."""
        fn = getattr(self, f"_tool_{function_name}", None)
        if fn is None:
            return json.dumps({"error": f"Unknown function: {function_name}"})
        try:
            result = fn(arguments)
            return json.dumps(result, ensure_ascii=False)
        except Exception as e:
            return json.dumps({"error": str(e)})

    # ── pie_chart ─────────────────────────────────────────────────────────

    def _tool_pie_chart(self, args: dict) -> dict:
        labels = args.get("labels", [])
        values = args.get("values", [])
        title = args.get("title", "Pie Chart")

        if len(labels) != len(values):
            return {"error": f"labels length ({len(labels)}) != values length ({len(values)})"}
        if not labels:
            return {"error": "labels cannot be empty"}

        self._counter += 1
        filename = f"chart_{self._counter:04d}.png"
        filepath = os.path.join(self._chart_dir, filename)

        fig, ax = plt.subplots(figsize=(7, 5))
        wedges, texts, autotexts = ax.pie(
            values, labels=None, autopct="%1.1f%%",
            colors=COLORS[:len(labels)], startangle=90,
            pctdistance=0.6,
        )
        # Legend with labels + values
        legend_labels = [
            f"{l}  ({v})" for l, v in zip(labels, values)
        ]
        ax.legend(wedges, legend_labels, title=None,
                  loc="center left", bbox_to_anchor=(1, 0, 0.5, 1),
                  fontsize=9)
        ax.set_title(title, fontsize=13, fontweight="bold", pad=15)
        fig.tight_layout()
        fig.savefig(filepath, dpi=150, bbox_inches="tight")
        plt.close(fig)

        return {
            "chart_type": "pie",
            "title": title,
            "file_path": f"charts/{filename}",
            "labels": labels,
            "values": values,
        }

    # ── bar_chart ──────────────────────────────────────────────────────────

    def _tool_bar_chart(self, args: dict) -> dict:
        categories = args.get("categories", [])
        values = args.get("values", [])
        title = args.get("title", "Bar Chart")
        xlabel = args.get("xlabel", "")
        ylabel = args.get("ylabel", "")

        if len(categories) != len(values):
            return {"error": f"categories length ({len(categories)}) != values length ({len(values)})"}
        if not categories:
            return {"error": "categories cannot be empty"}

        self._counter += 1
        filename = f"chart_{self._counter:04d}.png"
        filepath = os.path.join(self._chart_dir, filename)

        fig, ax = plt.subplots(figsize=(9, 5))
        bar_colors = COLORS[:len(categories)]
        bars = ax.bar(range(len(categories)), values, color=bar_colors, edgecolor="white", linewidth=0.5)
        ax.set_xticks(range(len(categories)))
        ax.set_xticklabels(categories, rotation=30, ha="right", fontsize=9)
        ax.set_title(title, fontsize=13, fontweight="bold", pad=12)
        if xlabel:
            ax.set_xlabel(xlabel, fontsize=10)
        if ylabel:
            ax.set_ylabel(ylabel, fontsize=10)

        # Value labels on bars
        for bar, val in zip(bars, values):
            ax.text(bar.get_x() + bar.get_width() / 2, bar.get_height() + max(values) * 0.02,
                    str(val), ha="center", va="bottom", fontsize=9, fontweight="bold")

        ax.spines["top"].set_visible(False)
        ax.spines["right"].set_visible(False)
        fig.tight_layout()
        fig.savefig(filepath, dpi=150, bbox_inches="tight")
        plt.close(fig)

        return {
            "chart_type": "bar",
            "title": title,
            "file_path": f"charts/{filename}",
            "categories": categories,
            "values": values,
        }

    # ── line_chart ─────────────────────────────────────────────────────────

    def _tool_line_chart(self, args: dict) -> dict:
        x_labels = args.get("x_labels", [])
        y_values = args.get("y_values", [])
        title = args.get("title", "Line Chart")
        xlabel = args.get("xlabel", "")
        ylabel = args.get("ylabel", "")

        if len(x_labels) != len(y_values):
            return {"error": f"x_labels length ({len(x_labels)}) != y_values length ({len(y_values)})"}
        if not x_labels:
            return {"error": "x_labels cannot be empty"}

        self._counter += 1
        filename = f"chart_{self._counter:04d}.png"
        filepath = os.path.join(self._chart_dir, filename)

        fig, ax = plt.subplots(figsize=(9, 5))
        ax.plot(range(len(x_labels)), y_values, marker="o", linewidth=2,
                markersize=6, color=COLORS[0])
        ax.set_xticks(range(len(x_labels)))
        ax.set_xticklabels(x_labels, rotation=30, ha="right", fontsize=9)
        ax.set_title(title, fontsize=13, fontweight="bold", pad=12)
        if xlabel:
            ax.set_xlabel(xlabel, fontsize=10)
        if ylabel:
            ax.set_ylabel(ylabel, fontsize=10)
        ax.spines["top"].set_visible(False)
        ax.spines["right"].set_visible(False)
        ax.grid(axis="y", alpha=0.3)
        fig.tight_layout()
        fig.savefig(filepath, dpi=150, bbox_inches="tight")
        plt.close(fig)

        return {
            "chart_type": "line",
            "title": title,
            "file_path": f"charts/{filename}",
            "x_labels": x_labels,
            "y_values": y_values,
        }
