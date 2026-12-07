"""LLM provider abstraction with one internal message / tool-call format (SPEC §6).

Internal format: :class:`Message` (role system|user|assistant|tool, content, tool_calls,
tool_call_id) and :class:`ToolCall` (id, name, arguments dict). Each client translates to
and from its provider:

* :class:`OpenAICompatibleClient` — ``chat.completions`` with ``tools=[{"type": "function", ...}]``
  and ``role="tool"`` messages carrying ``tool_call_id`` (OpenAI, Qwen … via ``base_url``);
* :class:`DeepSeekClient` — the OpenAI-compatible client for api.deepseek.com (SPEC §13.3): thinking
  disabled by default via ``extra_body``; with thinking enabled, every assistant ``reasoning_content``
  is stored and sent back (DeepSeek returns 400 otherwise when tools are used);
* :class:`AnthropicClient` — Messages API with ``tools=[{name, description, input_schema}]``,
  ``tool_use`` / ``tool_result`` content blocks and ``system`` as a top-level parameter;
* :class:`~bimsafe.agent.planner.OfflinePlanner` — deterministic, no network.

SDKs are imported lazily. Keys come from arguments, environment variables or the git-ignored
``.env`` (see :func:`bimsafe.config.setting`); they are never logged, printed or included in errors.
"""
from __future__ import annotations

import importlib.util
import inspect
import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Optional, Protocol, Tuple

from ..config import (DEFAULT_ANTHROPIC_MODEL, DEFAULT_DEEPSEEK_BASE_URL, DEFAULT_DEEPSEEK_MODEL, DEFAULT_LLM_MAX_TOKENS,
                      DEFAULT_LLM_MAX_TOKENS_THINKING, DEFAULT_LLM_TIMEOUT_S, DEFAULT_OPENAI_MODEL, setting)

log = logging.getLogger(__name__)

#: OpenAI-compatible presets (base URL and default model); the key comes from args or OPENAI_API_KEY.
PROVIDER_PRESETS: dict[str, dict[str, str]] = {
    "qwen": {"base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1", "model": "qwen-plus"},
}
_KEY_PATTERN = re.compile(r"(sk-[A-Za-z0-9_\-*]{4,}|Bearer\s+\S+|(?:api[-_ ]?key|x-api-key|authorization)"
                          r"[\"']?\s*[:=]\s*[\"']?(?:(?:basic|bearer|token)\s+)?[^\s,;\"']{8,})", re.I)


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)


@dataclass
class Message:
    role: str  # system | user | assistant | tool
    content: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    tool_call_id: str = ""
    name: str = ""  # tool name for role="tool"
    reasoning: str = ""  # DeepSeek thinking mode: reasoning_content of an assistant turn


@dataclass
class LLMResponse:
    content: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    stop_reason: str = ""
    usage: dict[str, int] = field(default_factory=dict)
    reasoning: str = ""  # reasoning_content (DeepSeek thinking mode)


class LLMError(RuntimeError):
    """A provider call failed; the message is safe to show (no API key)."""


class ChatClient(Protocol):
    provider: str
    model: str

    def complete(self, system: str, messages: list[Message], tools: list[dict[str, Any]]) -> LLMResponse: ...


def _get(obj: Any, name: str, default: Any = None) -> Any:
    """Attribute or key access (SDK objects, dicts and test doubles alike)."""
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def redact(text: str, secrets: tuple[str, ...] = ()) -> str:
    """Remove API keys (given secrets and key-like tokens) from a message."""
    for s in secrets:
        if s:
            text = text.replace(s, "***")
    return _KEY_PATTERN.sub("***", text)


def safe_error(provider: str, exc: Exception, secrets: tuple[str, ...] = ()) -> LLMError:
    msg = redact(str(exc), secrets).strip().replace("\n", " ")
    return LLMError(f"{provider} request failed ({type(exc).__name__}): {msg[:300]}")


def _accepts(fn: Any, name: str) -> bool:
    """True if ``fn`` takes keyword ``name`` (newer Anthropic SDKs dropped ``temperature``)."""
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return True
    return name in params or any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())


def _parse_args(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    try:
        val = json.loads(raw or "{}")
        return val if isinstance(val, dict) else {"_value": val}
    except (TypeError, ValueError):
        return {"_invalid_json": str(raw)[:200]}


# ----------------------------------------------------------------------------- OpenAI-compatible
def to_openai_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{"type": "function", "function": {"name": t["name"], "description": t["description"],
                                              "parameters": t["parameters"]}} for t in tools]


def to_openai_messages(system: str, messages: list[Message], include_reasoning: bool = False) -> list[dict[str, Any]]:
    """Internal -> chat.completions messages; ``include_reasoning`` re-sends ``reasoning_content`` (DeepSeek)."""
    out: list[dict[str, Any]] = [{"role": "system", "content": system}] if system else []
    for m in messages:
        if m.role == "tool":
            out.append({"role": "tool", "tool_call_id": m.tool_call_id, "content": m.content})
            continue
        if m.role == "assistant" and m.tool_calls:
            item: dict[str, Any] = {"role": "assistant", "content": m.content or None, "tool_calls": [
                {"id": c.id, "type": "function",
                 "function": {"name": c.name, "arguments": json.dumps(c.arguments, ensure_ascii=False)}}
                for c in m.tool_calls]}
        else:
            item = {"role": m.role, "content": m.content}
        if include_reasoning and m.role == "assistant":
            item["reasoning_content"] = m.reasoning or ""
        out.append(item)
    return out


def from_openai_response(resp: Any) -> LLMResponse:
    choice = (_get(resp, "choices") or [None])[0]
    if choice is None:
        raise LLMError("OpenAI-compatible response has no choices")
    msg = _get(choice, "message")
    calls = [ToolCall(id=str(_get(tc, "id") or f"call_{i}"), name=str(_get(_get(tc, "function"), "name")),
                      arguments=_parse_args(_get(_get(tc, "function"), "arguments")))
             for i, tc in enumerate(_get(msg, "tool_calls") or [])]
    usage = _get(resp, "usage")
    return LLMResponse(content=_get(msg, "content") or "", tool_calls=calls,
                       reasoning=str(_get(msg, "reasoning_content", "") or ""),
                       stop_reason=str(_get(choice, "finish_reason") or ""),
                       usage={"input_tokens": int(_get(usage, "prompt_tokens", 0) or 0),
                              "output_tokens": int(_get(usage, "completion_tokens", 0) or 0)} if usage else {})


class OpenAICompatibleClient:
    """OpenAI ``chat.completions`` client (also Qwen and other compatible endpoints)."""

    provider = "openai"
    label = "OpenAI-compatible"
    key_env = "OPENAI_API_KEY"

    def __init__(self, api_key: str | None = None, model: str | None = None, base_url: str | None = None,
                 temperature: float | None = 0.0, timeout: float = DEFAULT_LLM_TIMEOUT_S,
                 max_tokens: int = DEFAULT_LLM_MAX_TOKENS, sdk_client: Any = None,
                 extra_body: dict[str, Any] | None = None, include_reasoning: bool = False) -> None:
        self._api_key = api_key or setting("OPENAI_API_KEY")
        self.base_url = base_url or setting("OPENAI_BASE_URL") or None
        self.model = model or setting("OPENAI_MODEL") or DEFAULT_OPENAI_MODEL
        self.temperature, self.timeout, self.max_tokens = temperature, timeout, max_tokens
        self.extra_body, self.include_reasoning = extra_body, include_reasoning
        self._sdk = sdk_client

    def __repr__(self) -> str:
        return f"OpenAICompatibleClient(model={self.model!r}, base_url={self.base_url!r}, api_key=***)"

    def _client(self) -> Any:
        if self._sdk is None:
            if not self._api_key:
                raise LLMError(f"No API key: set {self.key_env} (environment or .env) or enter a key "
                               f"({self.label} provider)")
            try:
                from openai import OpenAI
            except ImportError as exc:
                raise LLMError("The 'openai' package is not installed (pip install openai)") from exc
            self._sdk = OpenAI(api_key=self._api_key, base_url=self.base_url, timeout=self.timeout)
        return self._sdk

    def complete(self, system: str, messages: list[Message], tools: list[dict[str, Any]]) -> LLMResponse:
        payload: dict[str, Any] = {"model": self.model, "max_tokens": self.max_tokens,
                                   "messages": to_openai_messages(system, messages, self.include_reasoning)}
        if tools:
            payload["tools"] = to_openai_tools(tools)
            payload["tool_choice"] = "auto"
        if self.temperature is not None:
            payload["temperature"] = self.temperature
        if self.extra_body:
            payload["extra_body"] = self.extra_body
        client = self._client()
        try:
            resp = client.chat.completions.create(**payload)
        except Exception as exc:
            raise safe_error(self.label, exc, (self._api_key,)) from None
        return from_openai_response(resp)


class DeepSeekClient(OpenAICompatibleClient):
    """DeepSeek via the OpenAI SDK (SPEC §13.3): base URL api.deepseek.com, default model deepseek-flash.

    DeepSeek enables thinking by default and, when tools are sent, requires every earlier assistant
    ``reasoning_content`` to be passed back. Default: ``extra_body={"thinking": {"type": "disabled"}}``.
    With ``thinking=True`` the reasoning is stored on each assistant message and re-sent, and the output limit
    is raised to at least ``DEFAULT_LLM_MAX_TOKENS_THINKING`` (8192) because the reasoning counts towards it.
    """

    provider = "deepseek"
    label = "DeepSeek"
    key_env = "DEEPSEEK_API_KEY"

    def __init__(self, api_key: str | None = None, model: str | None = None, base_url: str | None = None,
                 thinking: bool = False, temperature: float | None = 0.0, timeout: float = DEFAULT_LLM_TIMEOUT_S,
                 max_tokens: int = DEFAULT_LLM_MAX_TOKENS, sdk_client: Any = None) -> None:
        super().__init__(api_key=api_key or setting("DEEPSEEK_API_KEY"),
                         model=model or setting("DEEPSEEK_MODEL") or DEFAULT_DEEPSEEK_MODEL,
                         base_url=base_url or setting("DEEPSEEK_BASE_URL") or DEFAULT_DEEPSEEK_BASE_URL,
                         temperature=None if thinking else temperature, timeout=timeout,
                         max_tokens=max(max_tokens, DEFAULT_LLM_MAX_TOKENS_THINKING) if thinking else max_tokens,
                         sdk_client=sdk_client, include_reasoning=thinking,
                         extra_body={"thinking": {"type": "enabled" if thinking else "disabled"}})
        self.thinking = thinking

    def __repr__(self) -> str:
        return f"DeepSeekClient(model={self.model!r}, thinking={self.thinking}, api_key=***)"


# ----------------------------------------------------------------------------- Anthropic
def to_anthropic_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{"name": t["name"], "description": t["description"], "input_schema": t["parameters"]} for t in tools]


def to_anthropic_messages(messages: list[Message]) -> list[dict[str, Any]]:
    """Internal messages -> Anthropic messages (consecutive tool results merged into one user turn)."""
    out: list[dict[str, Any]] = []
    for m in messages:
        if m.role == "system":
            continue  # system is a top-level parameter
        if m.role == "tool":
            block = {"type": "tool_result", "tool_use_id": m.tool_call_id, "content": m.content}
            if '"error"' in m.content[:40]:
                block["is_error"] = True
            if out and out[-1]["role"] == "user" and isinstance(out[-1]["content"], list) \
                    and all(b.get("type") == "tool_result" for b in out[-1]["content"]):
                out[-1]["content"].append(block)
            else:
                out.append({"role": "user", "content": [block]})
        elif m.role == "assistant":
            blocks: list[dict[str, Any]] = [{"type": "text", "text": m.content}] if m.content else []
            blocks += [{"type": "tool_use", "id": c.id, "name": c.name, "input": c.arguments} for c in m.tool_calls]
            out.append({"role": "assistant", "content": blocks or [{"type": "text", "text": "(no text)"}]})
        else:
            out.append({"role": "user", "content": m.content})
    return out


def from_anthropic_response(resp: Any) -> LLMResponse:
    texts, calls = [], []
    for block in _get(resp, "content") or []:
        kind = _get(block, "type")
        if kind == "text":
            texts.append(_get(block, "text") or "")
        elif kind == "tool_use":
            calls.append(ToolCall(id=str(_get(block, "id")), name=str(_get(block, "name")),
                                  arguments=_parse_args(_get(block, "input"))))
    usage = _get(resp, "usage")
    return LLMResponse(content="\n".join(t for t in texts if t), tool_calls=calls,
                       stop_reason=str(_get(resp, "stop_reason") or ""),
                       usage={"input_tokens": int(_get(usage, "input_tokens", 0) or 0),
                              "output_tokens": int(_get(usage, "output_tokens", 0) or 0)} if usage else {})


class AnthropicClient:
    """Anthropic Messages API client (tool_use / tool_result blocks, top-level system prompt)."""

    provider = "anthropic"

    def __init__(self, api_key: str | None = None, model: str | None = None, temperature: float | None = None,
                 timeout: float = DEFAULT_LLM_TIMEOUT_S, max_tokens: int = DEFAULT_LLM_MAX_TOKENS,
                 sdk_client: Any = None, base_url: str | None = None) -> None:
        self._api_key = api_key or setting("ANTHROPIC_API_KEY")
        self.model = model or setting("ANTHROPIC_MODEL") or DEFAULT_ANTHROPIC_MODEL
        self.base_url = base_url or setting("ANTHROPIC_BASE_URL") or None
        self.temperature, self.timeout, self.max_tokens = temperature, timeout, max_tokens
        self._sdk = sdk_client

    def __repr__(self) -> str:
        return f"AnthropicClient(model={self.model!r}, api_key=***)"

    def _client(self) -> Any:
        if self._sdk is None:
            if not self._api_key:
                raise LLMError("No API key: set ANTHROPIC_API_KEY (environment or .env) or enter a key "
                               "(Anthropic provider)")
            try:
                import anthropic
            except ImportError as exc:
                raise LLMError("The 'anthropic' package is not installed (pip install anthropic)") from exc
            kwargs: dict[str, Any] = {"api_key": self._api_key, "timeout": self.timeout}
            if self.base_url:
                kwargs["base_url"] = self.base_url
            self._sdk = anthropic.Anthropic(**kwargs)
        return self._sdk

    def complete(self, system: str, messages: list[Message], tools: list[dict[str, Any]]) -> LLMResponse:
        payload: dict[str, Any] = {"model": self.model, "max_tokens": self.max_tokens,
                                   "messages": to_anthropic_messages(messages)}
        if system:
            payload["system"] = system
        if tools:
            payload["tools"] = to_anthropic_tools(tools)
        client = self._client()
        if self.temperature is not None and _accepts(client.messages.create, "temperature"):
            payload["temperature"] = self.temperature
        try:
            resp = client.messages.create(**payload)
        except Exception as exc:
            raise safe_error("Anthropic", exc, (self._api_key,)) from None
        return from_anthropic_response(resp)


# ----------------------------------------------------------------------------- factory
def _offline():
    from .planner import OfflinePlanner

    return OfflinePlanner()


def make_client(provider: str = "offline", api_key: str | None = None, model: str | None = None,
                base_url: str | None = None, **kwargs: Any) -> ChatClient:
    """Create a client: ``deepseek`` | ``openai`` (alias qwen) | ``anthropic`` | ``offline``.

    Arguments win over environment variables, which win over ``.env`` (DEEPSEEK_API_KEY / DEEPSEEK_MODEL /
    DEEPSEEK_BASE_URL, OPENAI_API_KEY / OPENAI_BASE_URL / OPENAI_MODEL, ANTHROPIC_API_KEY / ANTHROPIC_MODEL).
    ``thinking=True`` enables DeepSeek thinking mode.
    """
    p = (provider or "offline").strip().lower().replace("_", "-")
    if p in ("offline", "none", "offline-planner"):
        return _offline()
    if p == "deepseek":
        return DeepSeekClient(api_key=api_key, model=model, base_url=base_url, **kwargs)
    kwargs.pop("thinking", None)
    if p in ("openai", "openai-compatible", "qwen"):
        preset = PROVIDER_PRESETS.get(p, {})
        return OpenAICompatibleClient(api_key=api_key, model=model or preset.get("model"),
                                      base_url=base_url or preset.get("base_url"), **kwargs)
    if p in ("anthropic", "claude"):
        return AnthropicClient(api_key=api_key, model=model, base_url=base_url, **kwargs)
    raise ValueError(f"unknown provider {provider!r}; use offline, openai (deepseek, qwen) or anthropic")


def client_ready(client: Any) -> str:
    """'' if the client can make calls, else a reason (missing key or SDK) — checked before batch runs."""
    provider = getattr(client, "provider", "")
    if provider == "offline" or getattr(client, "_sdk", None) is not None:
        return ""
    sdk = {"openai": "openai", "deepseek": "openai", "anthropic": "anthropic"}.get(provider)
    if sdk and importlib.util.find_spec(sdk) is None:
        return f"the '{sdk}' package is not installed (pip install {sdk})"
    if not getattr(client, "_api_key", ""):
        env = getattr(client, "key_env", "ANTHROPIC_API_KEY")
        return f"no API key for provider '{provider}': set {env} (environment or .env)"
    return ""


def available_providers() -> list[dict[str, Any]]:
    """Providers with SDK / key availability (keys are reported as present or absent only)."""
    def sdk(name: str) -> bool:
        return importlib.util.find_spec(name) is not None

    return [
        {"id": "deepseek", "label": "DeepSeek", "sdk_installed": sdk("openai"),
         "key_configured": bool(setting("DEEPSEEK_API_KEY"))},
        {"id": "openai", "label": "OpenAI-compatible (OpenAI, Qwen)", "sdk_installed": sdk("openai"),
         "key_configured": bool(setting("OPENAI_API_KEY"))},
        {"id": "anthropic", "label": "Anthropic", "sdk_installed": sdk("anthropic"),
         "key_configured": bool(setting("ANTHROPIC_API_KEY"))},
        {"id": "offline", "label": "Offline planner (no API key)", "sdk_installed": True, "key_configured": True},
    ]


# ----------------------------------------------------------------------------- interpreter
INTERPRETER_PROMPT = (
    "You classify one construction-site inspection note. Reply with JSON only: "
    '{"condition": <one of the allowed conditions>, "evidence": <exact quote from the text>}. '
    "The evidence must be copied verbatim from the text. If the text does not clearly state the "
    'condition, answer {"condition": "unknown", "evidence": ""}.'
)


def _first_json(text: str) -> dict[str, Any]:
    """First balanced ``{...}`` object in the text that parses as JSON (strings and escapes respected)."""
    text = text or ""
    for start in (i for i, ch in enumerate(text) if ch == "{"):
        depth, in_str, esc = 0, False, False
        for end in range(start, len(text)):
            ch = text[end]
            if in_str:
                esc, in_str = (not esc and ch == "\\"), (in_str if esc or ch != '"' else False)
                continue
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    try:
                        value = json.loads(text[start:end + 1])
                    except ValueError:
                        break
                    if isinstance(value, dict):
                        return value
                    break
    raise ValueError("no JSON object in the reply")


def make_interpreter(client: ChatClient, checklist: Any = None
                     ) -> Optional[Callable[[str, str], Optional[Tuple[str, str]]]]:
    """LLM condition interpreter for :func:`bimsafe.normalize.normalize_condition` (None for offline).

    The pipeline accepts its answer only for an evidenced *hazard* condition.
    """
    if getattr(client, "provider", "") == "offline":
        return None

    def interpret(issue_type: str, text: str) -> Optional[Tuple[str, str]]:
        allowed = checklist.vocabulary(issue_type) if checklist is not None else []
        user = json.dumps({"issue_type": issue_type, "allowed_conditions": allowed, "text": text}, ensure_ascii=False)
        reply = client.complete(INTERPRETER_PROMPT, [Message(role="user", content=user)], [])
        data = _first_json(reply.content)
        return str(data.get("condition", "")), str(data.get("evidence", ""))

    return interpret


def __getattr__(name: str) -> Any:  # lazy re-export: llm.OfflinePlanner (SPEC §6)
    if name == "OfflinePlanner":
        from .planner import OfflinePlanner

        return OfflinePlanner
    raise AttributeError(name)
