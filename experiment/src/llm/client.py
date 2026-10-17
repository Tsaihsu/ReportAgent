"""
Unified LLM client supporting DeepSeek, OpenAI, and Anthropic APIs.

Single `chat()` method: pass `tools` for ReAct function-calling, omit for plain text.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from typing import Any, Optional

from ..utils.types import LLMCallRecord


@dataclass
class LLMResponse:
    """Standardized LLM response."""
    content: str
    input_tokens: int
    output_tokens: int
    total_tokens: int
    model: str
    provider: str
    duration_ms: float
    finish_reason: str = "stop"


class LLMClient:
    """
    Unified client for DeepSeek, OpenAI, and Anthropic.

    Usage:
        client = LLMClient(provider="deepseek", model="deepseek-chat")

        # Plain text call
        response = client.chat(
            system_prompt="You are an expert.",
            user_prompt="Explain testing.",
        )

        # ReAct tool-calling call
        response = client.chat(
            system_prompt="...",
            user_prompt="...",
            tools=[...],
            tool_executor=data_tools,
        )
    """

    _ENV_FILE_PATHS = [".env", "experiment/.env", "../experiment/.env"]

    @staticmethod
    def _load_env_file(env_path: str = ".env") -> dict[str, str]:
        result: dict[str, str] = {}
        try:
            with open(env_path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line or line.startswith("#"):
                        continue
                    if "=" in line:
                        key, _, value = line.partition("=")
                        result[key.strip()] = value.strip().strip('"').strip("'")
        except FileNotFoundError:
            pass
        return result

    def __init__(
        self,
        provider: str = "deepseek",
        model: Optional[str] = None,
        api_key: Optional[str] = None,
        api_base: Optional[str] = None,
        env_file: Optional[str] = None,
    ):
        self.provider = provider.lower()
        if self.provider not in ("deepseek", "openai", "anthropic"):
            raise ValueError(
                f"Unsupported provider: {provider}. "
                "Use 'deepseek', 'openai', or 'anthropic'."
            )

        env_key_map = {
            "deepseek": "DEEPSEEK_API_KEY",
            "openai": "OPENAI_API_KEY",
            "anthropic": "ANTHROPIC_API_KEY",
        }
        env_base_map = {
            "deepseek": "DEEPSEEK_BASE_URL",
            "openai": "OPENAI_BASE_URL",
            "anthropic": "ANTHROPIC_BASE_URL",
        }
        key_name = env_key_map[self.provider]
        base_name = env_base_map[self.provider]

        # Resolve env file once (shared between key and base lookup)
        resolved_env = {}
        search_paths = [env_file] if env_file else self._ENV_FILE_PATHS
        for path in search_paths:
            if path:
                data = self._load_env_file(path)
                if data:
                    resolved_env = data
                    break

        self.api_key = api_key or os.getenv(key_name) or resolved_env.get(key_name)
        if not self.api_key:
            raise ValueError(
                f"No API key found for provider '{self.provider}'.\n"
                f"  1. export {key_name}='your-key'\n"
                f"  2. .env file: {key_name}=your-key\n"
                f"  3. Pass api_key parameter to LLMClient()"
            )

        self.model = model or {
            "deepseek": "deepseek-chat",
            "openai": "gpt-4o",
            "anthropic": "claude-opus-5-2025-06-01",
        }[self.provider]

        self.api_base = api_base or os.getenv(base_name) or resolved_env.get(base_name) or {
            "deepseek": "https://api.deepseek.com/v1",
            "openai": "https://api.openai.com/v1",
            "anthropic": "https://api.anthropic.com/v1",
        }[self.provider]

    # ── Public API ────────────────────────────────────────────────────────

    def chat(
        self,
        system_prompt: str,
        user_prompt: str,
        agent_name: str = "unknown",
        purpose: str = "general",
        temperature: float = 0.3,
        max_tokens: int = 16384,
        logger: Any = None,
        # ── ReAct tool-calling (optional) ──────────────────────────────
        tools: list[dict] | None = None,
        tool_executor: Any = None,
        max_tool_rounds: int = 6,
    ) -> LLMResponse:
        """
        Send a chat completion request.

        When `tools` and `tool_executor` are provided, runs a ReAct loop:
        model may call tools → execute → feed results back → repeat until
        the model produces a final text response or max rounds reached.

        Without tools: plain text completion.
        """
        import requests

        messages: list[dict] = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]

        total_input_tokens = 0
        total_output_tokens = 0
        start_time = time.time()
        use_tools = bool(tools and tool_executor)
        final_content = ""  # captured for logging at the end
        all_tool_calls: list[dict] = []  # accumulated across all rounds
        all_rounds: list[dict] = []  # per-round interaction log

        max_rounds = (max_tool_rounds + 1) if use_tools else 1
        accumulated_tool_results: list[dict] = []  # across all rounds
        for round_num in range(max_rounds):
            payload = {
                "model": self.model,
                "messages": messages,
                "temperature": temperature,
                "max_tokens": max_tokens,
                "stream": False,
            }
            if use_tools and round_num < max_tool_rounds:
                payload["tools"] = tools
                payload["tool_choice"] = "auto"
            if self.provider == "deepseek" and not use_tools:
                payload["thinking"] = {"type": "disabled"}

            # Snapshot the request for logging (skip tools schema to avoid bloat,
            # just record tool names)
            round_request = {
                "round": round_num + 1,
                "message_count": len(messages),
                "tool_choice": payload.get("tool_choice"),
                "tool_names": [t["function"]["name"] for t in (tools or [])] if tools else None,
                "has_thinking": "thinking" not in payload,
            }

            data = self._api_post(payload)
            total_input_tokens += data.get("usage", {}).get("prompt_tokens", 0)
            total_output_tokens += data.get("usage", {}).get("completion_tokens", 0)

            choice = data["choices"][0]
            msg = choice["message"]
            tool_calls = msg.get("tool_calls", [])

            # ── DSML fallback: DeepSeek sometimes emits tool calls as
            # DSML markup in `content` instead of the structured `tool_calls`
            # field.  Parse DSML → synthesize tool_calls → strip from content.
            if use_tools and not tool_calls and isinstance(msg.get("content"), str):
                dsml_tool_calls, clean_content = _parse_dsml_tool_calls(
                    msg["content"]
                )
                if dsml_tool_calls:
                    tool_calls = dsml_tool_calls
                    msg["content"] = clean_content

            # ── ReAct: tool-calling branch ────────────────────────────
            if use_tools and tool_calls and round_num < max_tool_rounds:
                # Intermediate round: model called tools, not done yet.
                # Clear content so internal monologue ("Let me check...")
                # doesn't leak into subsequent rounds and pollute the final output.
                messages.append({
                    "role": "assistant",
                    "content": "",
                    "tool_calls": tool_calls,
                })
                round_tools = []
                parse_failures = 0
                for tc in tool_calls:
                    fn_name = tc["function"]["name"]
                    raw_args = tc["function"]["arguments"]
                    fn_args = None
                    # ── Parse arguments JSON ──────────────────────────
                    try:
                        fn_args = json.loads(raw_args)
                    except (json.JSONDecodeError, TypeError) as e:
                        # Try salvage: extract valid JSON substring from garbled args
                        salvaged = _salvage_json(raw_args)
                        if salvaged:
                            try:
                                fn_args = json.loads(salvaged)
                            except (json.JSONDecodeError, TypeError):
                                pass
                    if fn_args is None:
                        parse_failures += 1
                        if logger:
                            logger.logger.warning(
                                f"LLM TOOL PARSE ERROR [{agent_name}]: "
                                f"tool={fn_name}, args={raw_args[:200]}"
                            )
                        continue  # skip this malformed tool call
                    # ── Execute ────────────────────────────────────────
                    fn_result = tool_executor.call(fn_name, fn_args)
                    tc_record = {
                        "round": round_num + 1,
                        "name": fn_name,
                        "arguments": fn_args,
                        "result_preview": str(fn_result)[:500],
                    }
                    all_tool_calls.append(tc_record)
                    round_tools.append(tc_record)
                    messages.append({
                        "role": "tool",
                        "tool_call_id": tc["id"],
                        "content": fn_result,
                    })
                # If every tool call in this round failed to parse, inject
                # a retry message (same pattern as empty-content retry below)
                # and continue to the next round without tools.
                if parse_failures > 0 and parse_failures == len(tool_calls):
                    if logger:
                        logger.logger.warning(
                            f"LLM TOOL ALL PARSE FAIL [{agent_name}]: "
                            f"all {len(tool_calls)} tool calls had malformed arguments, "
                            f"retrying without tools"
                        )
                    messages.append({"role": "assistant", "content": ""})
                    messages.append({
                        "role": "user",
                        "content": (
                            "你刚才的工具调用参数格式有误，无法解析。"
                            "请直接输出最终内容（JSON 或 Markdown），不要再调用工具。"
                        ),
                    })
                    # Retry without tools in the next round
                    continue
                accumulated_tool_results.extend(round_tools)
                all_rounds.append({
                    "round": round_num + 1,
                    "type": "tool_calls",
                    "request": round_request,
                    "model_content": msg.get("content") or "",
                    "tools_called": round_tools,
                })
                if logger:
                    logger.logger.info(
                        f"LLM TOOL CALL [{agent_name}]: {len(tool_calls)} tools "
                        f"({', '.join(tc['function']['name'] for tc in tool_calls)})"
                    )
                continue

            # ── Final text response ───────────────────────────────────
            content = msg.get("content", "")
            all_rounds.append({
                "round": round_num + 1,
                "type": "final_response",
                "request": round_request,
                "content": content,
                "all_tool_results": accumulated_tool_results,
                "full_messages": _serialize_messages(messages),
            })
            # If the model produced empty content after exhausting tool rounds,
            # retry once without tools to force a plain-text answer.
            if use_tools and not content.strip():
                messages.append({"role": "assistant", "content": ""})
                messages.append({
                    "role": "user",
                    "content": (
                        "你刚才只调用了工具或输出了思考过程，没有给出正式回复。"
                        "请直接输出最终内容（JSON 或 Markdown），不要再调用工具或思考。"
                    ),
                })
                # Retry without tools — force plain text output
                try:
                    payload2 = {
                        "model": self.model,
                        "messages": messages,
                        "temperature": temperature,
                        "max_tokens": max_tokens,
                        "stream": False,
                    }
                    data2 = self._api_post(payload2)
                    total_input_tokens += data2.get("usage", {}).get("prompt_tokens", 0)
                    total_output_tokens += data2.get("usage", {}).get("completion_tokens", 0)
                    content = data2["choices"][0]["message"].get("content", "")
                except Exception:
                    # Retry failed — return what we have (empty, will be caught by caller)
                    pass
            # Salvage: if Validator model output narrative before JSON
            # (ignoring prompt), strip preamble and keep only the JSON.
            if (use_tools and content.strip()
                    and not content.strip().startswith(('{', '['))
                    and 'validate_' in purpose):
                salvaged = _salvage_json(content)
                if salvaged:
                    content = salvaged

            final_content = content
            elapsed = (time.time() - start_time) * 1000

            result = LLMResponse(
                content=content,
                input_tokens=total_input_tokens,
                output_tokens=total_output_tokens,
                total_tokens=total_input_tokens + total_output_tokens,
                model=data.get("model", self.model),
                provider=self.provider,
                duration_ms=elapsed,
                finish_reason=choice.get("finish_reason", "stop"),
            )

            if logger:
                record = LLMCallRecord(
                    call_id="",
                    agent_name=agent_name,
                    purpose=purpose,
                    model=self.model,
                    provider=self.provider,
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    response=content,
                    input_tokens=result.input_tokens,
                    output_tokens=result.output_tokens,
                    total_tokens=result.total_tokens,
                    duration_ms=elapsed,
                    tool_calls=all_tool_calls,
                    rounds=all_rounds,
                )
                logger.log_llm_call(record)

            return result

        # Fallback (should not normally be reached)
        return LLMResponse(
            content=final_content or "",
            input_tokens=total_input_tokens,
            output_tokens=total_output_tokens,
            total_tokens=total_input_tokens + total_output_tokens,
            model=self.model,
            provider=self.provider,
            duration_ms=(time.time() - start_time) * 1000,
        )

    # ── HTTP helpers ─────────────────────────────────────────────────────

    def _api_post(self, payload: dict) -> dict:
        """POST to the provider's API with retry on transient errors."""
        import requests

        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        max_retries = 3
        for attempt in range(max_retries):
            try:
                resp = requests.post(
                    f"{self.api_base}/chat/completions",
                    headers=headers,
                    json=payload,
                    timeout=300,
                    proxies={"http": None, "https": None},
                )
                resp.raise_for_status()
                return resp.json()
            except (requests.exceptions.ConnectionError,
                    requests.exceptions.Timeout,
                    requests.exceptions.ChunkedEncodingError):
                if attempt == max_retries - 1:
                    raise
                time.sleep(2 ** attempt)

    def estimate_tokens(self, text: str) -> int:
        """Rough token estimation (4 chars ~= 1 token)."""
        return len(text) // 4


# ── DSML Parser ─────────────────────────────────────────────────────────

def _serialize_messages(messages: list[dict]) -> list[dict]:
    """Serialize messages for logging — truncate long content fields."""
    result = []
    for m in messages:
        entry = {"role": m["role"]}
        if m.get("content"):
            c = str(m["content"])
            entry["content"] = c[:2000] + ("..." if len(c) > 2000 else "")
        if m.get("tool_calls"):
            entry["tool_calls"] = [
                {"name": tc["function"]["name"], "arguments": tc["function"]["arguments"]}
                for tc in m["tool_calls"]
            ]
        if m.get("tool_call_id"):
            entry["tool_call_id"] = m["tool_call_id"]
            c = str(m.get("content", ""))
            entry["content"] = c[:2000] + ("..." if len(c) > 2000 else "")
        result.append(entry)
    return result


def _parse_dsml_tool_calls(content: str) -> tuple[list[dict], str]:
    """
    Parse DeepSeek DSML markup from content and convert to structured tool_calls.

    DeepSeek's tokenizer sometimes emits tool calls as inline DSML text:
      <｜DSML｜tool_calls>
      <｜DSML｜invoke name="function_name">
      <｜DSML｜parameter name="x" string="true">value</｜DSML｜parameter>
      </｜DSML｜invoke>
      </｜DSML｜tool_calls>

    Returns (tool_calls_list, cleaned_content).
    """
    import re
    _DBL = '｜｜'  # two U+FF5C full-width vertical bars

    result: list[dict] = []
    cleaned = content

    # Match: <||DSML||invoke name="..."[ other attrs]> ... </||DSML||invoke>
    _invoke_pat = (
        re.escape(f'<{_DBL}DSML{_DBL}invoke') + r'\s+([^>]*?)>'
        r'(.*?)'
        + re.escape(f'</{_DBL}DSML{_DBL}invoke>')
    )
    for match in re.finditer(_invoke_pat, cleaned, re.DOTALL):
        attrs_str = match.group(1)
        body = match.group(2)

        # Extract invoke name
        name_match = re.search(r'name\s*=\s*"([^"]+)"', attrs_str)
        if not name_match:
            continue
        fn_name = name_match.group(1)

        # Extract parameters
        params: dict = {}
        _param_pat = (
            re.escape(f'<{_DBL}DSML{_DBL}parameter') + r'\s+([^>]*?)>'
            r'(.*?)'
            + re.escape(f'</{_DBL}DSML{_DBL}parameter>')
        )
        for pm in re.finditer(_param_pat, body, re.DOTALL):
            pattrs = pm.group(1)
            pval = pm.group(2).strip()
            pname_match = re.search(r'name\s*=\s*"([^"]+)"', pattrs)
            if not pname_match:
                continue
            pname = pname_match.group(1)
            string_attr = re.search(r'string\s*=\s*"([^"]+)"', pattrs)
            if string_attr and string_attr.group(1) == "true":
                params[pname] = pval  # string value
            else:
                try:
                    params[pname] = json.loads(pval)  # number / bool / etc.
                except (json.JSONDecodeError, ValueError):
                    params[pname] = pval

        call_id = f"dsml_{fn_name}_{len(result)}"
        result.append({
            "id": call_id,
            "type": "function",
            "function": {
                "name": fn_name,
                "arguments": json.dumps(params, ensure_ascii=False),
            },
        })

    # Strip DSML blocks from content
    # Outer wrapper: <||DSML||tool_calls> ... </||DSML||tool_calls>
    cleaned = re.sub(
        re.escape(f'<{_DBL}DSML{_DBL}tool_calls') + r'\b[^>]*>'
        r'.*?'
        + re.escape(f'</{_DBL}DSML{_DBL}tool_calls>'),
        '', cleaned, flags=re.DOTALL,
    )
    # Any remaining invoke blocks (without outer wrapper)
    cleaned = re.sub(_invoke_pat, '', cleaned, flags=re.DOTALL)
    # Any stray DSML tags
    cleaned = re.sub(
        rf'</?\s*{re.escape(f"{_DBL}DSML{_DBL}")}\w+\b[^>]*/?\s*>',
        '', cleaned,
    )
    cleaned = re.sub(r'</?\s*(?:invoke|function_call|tool_calls)\b[^>]*/?>',
                     '', cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r'\n{3,}', '\n\n', cleaned).strip()

    return result, cleaned


def _salvage_json(text: str) -> str | None:
    """If text contains a JSON object embedded in narrative, extract just the JSON.

    Tries: 1) ```json fence  2) last { ... } block in the text.
    Returns the JSON substring, or None if nothing found.
    """
    import re as _re
    # Try ```json ... ``` fence
    m = _re.search(r'```(?:json)?\s*\n?(.*?)\n?```', text, _re.DOTALL)
    if m:
        candidate = m.group(1).strip()
        if candidate.startswith('{') or candidate.startswith('['):
            return candidate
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
                candidate = text[start:i + 1]
                # Only accept if it looks like a validation result
                if '"issues"' in candidate or '"approved"' in candidate:
                    return candidate
                start = -1
    return None
