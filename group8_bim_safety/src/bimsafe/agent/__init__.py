"""Tool-calling agent: tools over the deterministic pipeline, LLM providers, guardrails.

The agent explains results; it never decides a status. Statuses come only from the
``check_*`` tools, which call :mod:`bimsafe.rules`.
"""
from __future__ import annotations

from .agent import AgentResult, run_agent
from .guardrails import GuardrailReport, validate_narrative
from .llm import (
    AnthropicClient, DeepSeekClient, LLMError, OfflinePlanner, OpenAICompatibleClient, available_providers,
    make_client, make_interpreter,
)
from .tools import AgentSettings, ToolBox

__all__ = [
    "AgentResult", "run_agent", "GuardrailReport", "validate_narrative", "AnthropicClient", "DeepSeekClient", "LLMError",
    "OfflinePlanner", "OpenAICompatibleClient", "available_providers", "make_client", "make_interpreter",
    "AgentSettings", "ToolBox",
]
