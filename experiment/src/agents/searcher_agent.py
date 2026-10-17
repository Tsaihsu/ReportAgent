"""
SearcherAgent — ReAct-powered data retrieval for Reader's information requests.

The Reader gives high-level requests ("need performance data"), and the Searcher
uses ReAct with tools to figure out WHERE to find that data:
  - explore MaterialIndex categories
  - read raw artifact files
  - search the web (Bing)
"""

from __future__ import annotations

import json
import re as _re
from typing import Any

from ..utils.types import InformationRequest, MaterialIndex, RetrievedInformation, StructuredContext
from ..utils.logger import ReportAgentLogger


# ── Data Category Registry ─────────────────────────────────────────────────

DATA_CATEGORY_REGISTRY: dict[str, dict[str, Any]] = {
    "test_execution": {
        "fields": ["test_cases", "execution_summary"],
        "label": "Test Execution Results",
        "description": "Test case records and execution summary (pass/fail/skip counts)",
    },
    "defects": {
        "fields": ["defects"],
        "label": "Defect Records",
        "description": "All defect/bug records with severity, component, root cause, status",
    },
    "performance": {
        "fields": ["performance_metrics"],
        "label": "Performance Metrics",
        "description": "Response times, throughput, failure rates per API endpoint",
    },
    "coverage": {
        "fields": ["coverage_data"],
        "label": "Code Coverage Data",
        "description": "Line and branch coverage percentages by file",
    },
    "security": {
        "fields": ["security_issues"],
        "label": "Security Scan Results",
        "description": "Vulnerability findings from static analysis (Bandit, etc.)",
    },
    "lint": {
        "fields": ["lint_issues"],
        "label": "Static Analysis / Lint Results",
        "description": "Code quality issues from ESLint, golangci-lint, pylint, etc.",
    },
    "raw": {
        "fields": ["raw_artifacts"],
        "label": "Raw Test Artifacts",
        "description": "Original unprocessed test output files",
    },
    "all": {
        "fields": ["test_cases", "defects", "performance_metrics",
                    "coverage_data", "security_issues", "lint_issues",
                    "execution_summary"],
        "label": "All Available Data",
        "description": "Complete material index contents",
    },
}


SEARCHER_SYSTEM_PROMPT = """\
You are the SearcherAgent — a data retrieval specialist in an automated test report
generation pipeline. Your job is to find the right data to satisfy the Reader's
information requests.

## Your Tools
- `list_categories()` — see what data categories are available (with item counts)
- `get_data(category)` — retrieve ALL data from a specific category
- `list_raw_files()` — list raw artifact files on disk
- `read_raw_file(filename)` — read a specific raw artifact file
- `search_web(query)` — Bing web search for external knowledge

## Workflow
1. For each request, check `data_category`. If set (not \"all\"), call
   `get_data(category)` directly — NO exploration needed.
2. For `category=\"external\"` requests, call `search_web(query)`.
3. Return a JSON array: [{\"request_id\": \"...\", \"found\": true/false,
   \"source\": \"...\", \"content\": \"...\"}]
4. One call per unique category.
5. **CRITICAL**: Return ONLY the JSON array. No commentary between tool calls.
   No "Let me try", no "The search failed", no explanations. Only JSON.
"""

SEARCHER_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "list_categories",
            "description": "List all available MaterialIndex data categories with item counts. Use this first to understand what data is available.",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_data",
            "description": (
                "Retrieve ALL data from a specific MaterialIndex category. "
                "Valid categories: test_execution, defects, performance, coverage, "
                "security, lint, raw, all. Returns formatted entity list."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "category": {
                        "type": "string",
                        "enum": ["test_execution", "defects", "performance",
                                  "coverage", "security", "lint", "raw", "all"],
                        "description": "Which data category to retrieve.",
                    },
                },
                "required": ["category"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_raw_files",
            "description": "List all raw artifact files available on disk with their sizes.",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_raw_file",
            "description": "Read the contents of a specific raw artifact file.",
            "parameters": {
                "type": "object",
                "properties": {
                    "filename": {
                        "type": "string",
                        "description": "Name of the raw artifact file to read.",
                    },
                },
                "required": ["filename"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_web",
            "description": "Search the web via Bing for external knowledge (benchmarks, standards, best practices).",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Search query string.",
                    },
                },
                "required": ["query"],
            },
        },
    },
]


class SearcherTools:
    """Executes the SearcherAgent's tools against a MaterialIndex."""

    def __init__(self, material_index: MaterialIndex):
        self.mi = material_index

    def call(self, function_name: str, arguments: dict[str, Any]) -> str:
        fn = getattr(self, f"_tool_{function_name}", None)
        if fn is None:
            return json.dumps({"error": f"Unknown function: {function_name}"})
        try:
            return json.dumps(fn(arguments), ensure_ascii=False, default=str)
        except Exception as e:
            return json.dumps({"error": str(e)})

    def _tool_list_categories(self, _args: dict) -> dict:
        cats = {}
        for name, entry in DATA_CATEGORY_REGISTRY.items():
            total = 0
            for field_name in entry["fields"]:
                field_data = getattr(self.mi, field_name, None)
                if isinstance(field_data, list):
                    total += len(field_data)
                elif isinstance(field_data, dict):
                    total += len(field_data)
            cats[name] = {"label": entry["label"], "count": total}
        return {"categories": cats}

    def _tool_get_data(self, args: dict) -> dict:
        category = args.get("category", "")
        entry = DATA_CATEGORY_REGISTRY.get(category)
        if entry is None:
            return {"error": f"Unknown category: {category}", "found": False}

        results = []
        for field_name in entry["fields"]:
            field_data = getattr(self.mi, field_name, None)
            if field_data is None:
                continue
            if isinstance(field_data, list) and field_data:
                formatted = self._format_entity_list(field_data, field_name, category)
                results.append({"field": field_name, "count": len(field_data), "data": formatted})
            elif isinstance(field_data, dict) and field_data:
                results.append({"field": field_name, "data": json.dumps(field_data, default=str)})

        return {
            "category": category,
            "label": entry["label"],
            "found": len(results) > 0,
            "results": results,
        }

    def _tool_list_raw_files(self, _args: dict) -> dict:
        raw = self.mi.raw_artifacts or {}
        files = {name: len(content) for name, content in raw.items()}
        return {"raw_files": files, "count": len(files)}

    def _tool_read_raw_file(self, args: dict) -> dict:
        filename = args.get("filename", "")
        raw = self.mi.raw_artifacts or {}
        content = raw.get(filename)
        if content is None:
            return {"error": f"File not found: {filename}", "found": False}
        return {
            "filename": filename,
            "size": len(content),
            "found": True,
            "content": content[:12000],  # truncate large files
        }

    def _tool_search_web(self, args: dict) -> dict:
        query = args.get("query", "")
        if not query.strip():
            return {"error": "Empty query"}
        html_snippets = self._bing_search(query)
        return {"query": query, "found": bool(html_snippets), "results": html_snippets[:5000]}

    @staticmethod
    def _bing_search(query: str) -> str:
        import requests as _requests
        import urllib3
        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

        try:
            params = {"q": query[:300], "ensearch": "1", "setmkt": "en-US", "count": "10"}
            resp = _requests.get(
                "https://cn.bing.com/search",
                params=params,
                headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0.0.0 Safari/537.36"},
                timeout=12,
                proxies={"http": None, "https": None},
                verify=False,
            )
            resp.raise_for_status()
        except Exception:
            return ""

        from bs4 import BeautifulSoup
        soup = BeautifulSoup(resp.text, "html.parser")
        lines = []
        for i, algo in enumerate(soup.find_all(class_="b_algo")[:8]):
            h2 = algo.find("h2")
            if not h2 or not h2.find("a"):
                continue
            title = h2.get_text(strip=True)
            snippet = ""
            cap = algo.find(class_="b_caption")
            if cap and cap.find("p"):
                snippet = cap.find("p").get_text(strip=True)[:300]
            lines.append(f"[{i+1}] {title}\n  {snippet}")
        return "\n".join(lines)

    @staticmethod
    def _format_entity_list(entities: list, field_name: str, category: str) -> str:
        if not entities:
            return ""
        label = DATA_CATEGORY_REGISTRY.get(category, {}).get("label", field_name)
        lines = [f"## {label}  (total: {len(entities)})"]
        for i, entity in enumerate(entities, 1):
            type_name = type(entity).__name__
            if type_name == "TestCaseEntity":
                lines.append(
                    f"  [{i}] {entity.name} | status={entity.status.value} "
                    f"| duration={entity.duration:.3f}s | component={entity.component}"
                    + (f" | error={entity.error_message[:150]}" if entity.error_message else "")
                )
            elif type_name == "DefectEntity":
                lines.append(
                    f"  [{i}] {entity.id}: {entity.title} | severity={entity.severity.value} "
                    f"| status={entity.status} | component={entity.component}"
                    f"| root_cause={entity.root_cause[:200]}"
                )
            elif type_name == "PerformanceMetric":
                lines.append(
                    f"  [{i}] {entity.method} {entity.endpoint} | requests={entity.request_count} "
                    f"| failures={entity.failure_count} | median={entity.median_ms:.1f}ms "
                    f"| p95={entity.p95_ms:.1f}ms | throughput={entity.throughput_rps:.1f}rps"
                )
            elif type_name == "CoverageData":
                lines.append(
                    f"  [{i}] {entity.file_path} | {entity.lines_covered}/{entity.lines_total} lines "
                    f"({entity.percent_covered:.1f}%)"
                )
            elif type_name == "SecurityIssue":
                lines.append(
                    f"  [{i}] {entity.id}: {entity.title} | severity={entity.severity} "
                    f"| file={entity.file_path}:{entity.line_number}"
                    + (f" | CWE-{entity.cwe_id}" if entity.cwe_id else "")
                )
            elif type_name == "LintIssue":
                lines.append(
                    f"  [{i}] [{entity.linter}] {entity.file_path}:{entity.line} "
                    f"| {entity.severity}: {entity.message} ({entity.rule_id})"
                )
            else:
                lines.append(f"  [{i}] {entity}")
        return "\n".join(lines)


class SearcherAgent:
    """
    ReAct-powered data retrieval agent.

    The Reader gives high-level requests ("need performance test data"),
    and the Searcher uses ReAct with tools to explore available sources
    (MaterialIndex categories, raw files, web) and retrieve relevant data.
    """

    AGENT_NAME = "SearcherAgent"

    def __init__(self, logger: ReportAgentLogger | None = None,
                 llm_client: Any = None):
        self._logger = logger
        self._llm = llm_client

    # ── Public API ────────────────────────────────────────────────────────

    def search(
        self,
        requests: list[InformationRequest],
        material_index: MaterialIndex,
    ) -> list[RetrievedInformation]:
        """
        Fulfill information requests via ReAct.

        The Searcher LLM decides WHICH tools to call based on the Reader's
        requests. Falls back to direct lookup if no LLM or on error.
        """
        if self._llm is None:
            return self._search_direct(requests, material_index)

        tools = SearcherTools(material_index)
        prompt = self._build_prompt(requests, material_index)

        try:
            response = self._llm.chat(
                system_prompt=SEARCHER_SYSTEM_PROMPT,
                user_prompt=prompt,
                tools=SEARCHER_TOOLS,
                tool_executor=tools,
                agent_name=self.AGENT_NAME,
                purpose="search",
                temperature=0.2,
                max_tokens=32768,
                max_tool_rounds=5,
                logger=self._logger,
            )
            results = self._parse_response(response.content, requests)
        except Exception as e:
            self._log("search", f"ReAct failed ({e}), falling back")
            results = self._search_direct(requests, material_index)

        ext = sum(1 for r in results if r.source.startswith("external"))
        self._log("search",
                  f"{len(results)} items (internal={len(results)-ext}, external={ext}) "
                  f"for {len(requests)} requests")
        return results

    def _search_direct(
        self, requests: list[InformationRequest], mi: MaterialIndex
    ) -> list[RetrievedInformation]:
        """Direct category-based lookup (no LLM)."""
        all_results: list[RetrievedInformation] = []
        for req in requests:
            if req.category == "external":
                results = self._bing_lookup(req)
            else:
                category = getattr(req, 'data_category', None) or "all"
                results = self._retrieve_by_category(category, req, mi)
            all_results.extend(results)
        return all_results

    def assemble_context(
        self, section_id: str, retrieved: list[RetrievedInformation],
    ) -> StructuredContext:
        """Package retrieved information into a StructuredContext."""
        internal = [r for r in retrieved if not r.source.startswith("external")]
        external = [r for r in retrieved if r.source.startswith("external")]
        gaps = [f"Missing: {r.request_id}" for r in retrieved if not r.found]
        summaries = {
            "total_items": len(retrieved),
            "found_items": sum(1 for r in retrieved if r.found),
            "missing_items": sum(1 for r in retrieved if not r.found),
            "categories_covered": list(set(
                r.metadata.get("category", "unknown") for r in retrieved
            )),
        }
        return StructuredContext(
            section_id=section_id,
            internal_data=internal,
            external_knowledge=external,
            data_summaries=summaries,
            is_sufficient=len(gaps) == 0,
            remaining_gaps=gaps,
        )

    def merge_context(
        self, existing: StructuredContext, new_data: list[RetrievedInformation],
    ) -> StructuredContext:
        """Merge new results into existing context, replacing by category."""
        new_cats = {r.metadata.get("category", "unknown") for r in new_data}
        kept_int = [r for r in existing.internal_data
                    if r.metadata.get("category", "unknown") not in new_cats]
        kept_ext = [r for r in existing.external_knowledge
                    if r.metadata.get("category", "unknown") not in new_cats]
        merged_int = kept_int + [r for r in new_data if not r.source.startswith("external")]
        merged_ext = kept_ext + [r for r in new_data if r.source.startswith("external")]
        gaps = [f"Missing: {r.request_id}" for r in merged_int + merged_ext if not r.found]
        return StructuredContext(
            section_id=existing.section_id,
            internal_data=merged_int,
            external_knowledge=merged_ext,
            data_summaries={"total_items": len(merged_int) + len(merged_ext),
                            "found_items": sum(1 for r in merged_int + merged_ext if r.found),
                            "missing_items": len(gaps)},
            is_sufficient=len(gaps) == 0,
            remaining_gaps=gaps,
        )

    # ── Prompt ────────────────────────────────────────────────────────────

    def _build_prompt(self, requests: list[InformationRequest], mi: MaterialIndex) -> str:
        lines = ["# Reader's Information Requests\n"]
        for i, req in enumerate(requests, 1):
            lines.append(f"## Request {i}")
            lines.append(f"  ID: {req.request_id}")
            lines.append(f"  Category: {req.category}  |  Data category: {getattr(req, 'data_category', 'all')}")
            lines.append(f"  Query: {req.query}")
            lines.append(f"  Context: {req.context}")
            if req.source_hint:
                lines.append(f"  Hint: {req.source_hint}")
            lines.append("")
        lines.append("# Instructions")
        lines.append("For each request above, use the data_category field to decide:")
        lines.append("- Internal request → get_data(category) — ONE call per unique category.")
        lines.append("- External request → search_web(query).")
        lines.append("- Do NOT explore or list files. The Reader already specified categories.")
        lines.append("- Return a JSON array of findings — one entry per request.")
        return "\n".join(lines)

    # ── Response Parsing ──────────────────────────────────────────────────

    def _parse_response(
        self, content: str, requests: list[InformationRequest],
    ) -> list[RetrievedInformation]:
        """Parse the LLM's JSON response into RetrievedInformation objects."""
        import json
        text = content.strip()
        # Strip fences
        if text.startswith("```"):
            lines = text.split("\n")
            text = "\n".join(lines[1:-1] if lines[-1].strip() == "```" else lines[1:])
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            # Try extracting JSON array
            m = _re.search(r'\[.*\]', text, _re.DOTALL)
            if m:
                try:
                    data = json.loads(m.group())
                except json.JSONDecodeError:
                    return self._fallback_parse(content, requests)
            else:
                return self._fallback_parse(content, requests)

        if isinstance(data, dict):
            data = data.get("findings", data.get("results", [data]))

        results: list[RetrievedInformation] = []
        req_map = {r.request_id: r for r in requests}
        for item in data if isinstance(data, list) else [data]:
            rid = item.get("request_id", "")
            results.append(RetrievedInformation(
                request_id=rid,
                content=str(item.get("content", "")),
                source=str(item.get("source", "searcher_reAct")),
                relevance_score=float(item.get("relevance_score", 0.8)),
                found=bool(item.get("found", True)),
                metadata=item.get("metadata", {}),
            ))
        return results or self._fallback_parse(content, requests)

    def _fallback_parse(self, content: str, requests: list[InformationRequest]) -> list[RetrievedInformation]:
        """When JSON parsing fails, wrap the raw text as a single result."""
        return [RetrievedInformation(
            request_id="search_result",
            content=content[:8000],
            source="searcher_reAct",
            relevance_score=0.7,
            found=bool(content.strip()),
            metadata={"note": "Unparsed ReAct output"},
        )]

    # ── Direct lookup helpers (fallback / no-LLM path) ────────────────────

    def _retrieve_by_category(self, category: str, request: InformationRequest,
                              mi: MaterialIndex) -> list[RetrievedInformation]:
        entry = DATA_CATEGORY_REGISTRY.get(category)
        if entry is None:
            return self._bing_lookup(request)

        results: list[RetrievedInformation] = []
        found_any = False
        for field_name in entry["fields"]:
            field_data = getattr(mi, field_name, None)
            if field_data is None:
                continue
            if isinstance(field_data, list) and field_data:
                found_any = True
                formatted = SearcherTools._format_entity_list(field_data, field_name, category)
                results.append(RetrievedInformation(
                    request_id=request.request_id,
                    content=formatted,
                    source=f"material_index.{field_name}",
                    relevance_score=1.0,
                    found=True,
                    metadata={"category": category, "field": field_name,
                              "count": len(field_data), "is_full_dataset": True},
                ))
            elif isinstance(field_data, dict) and field_data:
                found_any = True
                results.append(RetrievedInformation(
                    request_id=request.request_id,
                    content=json.dumps(field_data, indent=2, default=str),
                    source=f"material_index.{field_name}",
                    relevance_score=1.0,
                    found=True,
                    metadata={"category": category, "field": field_name, "is_summary": True},
                ))

        if not found_any:
            ext = self._bing_lookup(request)
            if ext and any(r.found for r in ext):
                return ext
            results.append(RetrievedInformation(
                request_id=request.request_id,
                content=f"No data for category '{category}' ({entry['label']}).",
                source="internal_search",
                relevance_score=0.0,
                found=False,
                metadata={"category": category, "is_missing": True},
            ))
        return results

    def _bing_lookup(self, request: InformationRequest) -> list[RetrievedInformation]:
        query = request.query or request.context or ""
        snippets = SearcherTools._bing_search(query)
        if snippets:
            self._log("_bing_lookup", f"Bing: {len(snippets)} chars for '{query[:80]}'")
            return [RetrievedInformation(
                request_id=request.request_id,
                content=f"## Web Search: \"{query}\"\n{snippets}",
                source="external_bing",
                relevance_score=0.85,
                found=True,
                metadata={"external": True, "source_type": "bing", "query": query},
            )]
        return [RetrievedInformation(
            request_id=request.request_id,
            content=f"No web results for: {query}",
            source="external_search",
            relevance_score=0.0,
            found=False,
            metadata={"external": True, "query": query},
        )]

    # ── Logging ───────────────────────────────────────────────────────────

    def _log(self, method: str, *args):
        if self._logger:
            self._logger.logger.info(
                f"[{self.AGENT_NAME}.{method}] | {' '.join(str(a) for a in args)}"
            )
