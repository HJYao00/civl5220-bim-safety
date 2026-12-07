"""Provider clients with mocked SDKs: OpenAI tool_calls and Anthropic tool_use formats (SPEC §6)."""
from __future__ import annotations

import copy
from types import SimpleNamespace

import pytest
from anthropic.types import Message as AnthropicMessage
from openai.types.chat import ChatCompletion

from bimsafe.agent import AgentSettings, ToolBox, run_agent
from bimsafe.agent.llm import (AnthropicClient, LLMError, LLMResponse, Message, OpenAICompatibleClient, ToolCall,
                               available_providers, make_client, make_interpreter, to_anthropic_messages)
from bimsafe.pipeline import run_inspection

SECRET = "sk-test-SECRET-1234567890"


def oa_tool_response(calls: list[tuple[str, str, str]]) -> ChatCompletion:
    return ChatCompletion.model_validate({
        "id": "c1", "object": "chat.completion", "created": 0, "model": "gpt-test",
        "choices": [{"index": 0, "finish_reason": "tool_calls", "message": {
            "role": "assistant", "content": None,
            "tool_calls": [{"id": i, "type": "function", "function": {"name": n, "arguments": a}} for i, n, a in calls]}}],
        "usage": {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18}})


def oa_text_response(text: str) -> ChatCompletion:
    return ChatCompletion.model_validate({
        "id": "c2", "object": "chat.completion", "created": 0, "model": "gpt-test",
        "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": text}}]})


def an_response(blocks: list[dict], stop: str) -> AnthropicMessage:
    return AnthropicMessage.model_validate({"id": "m1", "type": "message", "role": "assistant", "model": "claude-test",
                                            "content": blocks, "stop_reason": stop, "stop_sequence": None,
                                            "usage": {"input_tokens": 20, "output_tokens": 9}})


class FakeOpenAISDK:
    """Stands in for ``openai.OpenAI()``: records payloads, replays responses."""

    def __init__(self, responses):
        self.payloads, self._responses = [], list(responses)
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **payload):
        self.payloads.append(copy.deepcopy(payload))
        item = self._responses.pop(0) if len(self._responses) > 1 else self._responses[0]
        if isinstance(item, Exception):
            raise item
        return item


class FakeAnthropicSDK:
    def __init__(self, responses, accept_temperature: bool = False):
        self.payloads, self._responses = [], list(responses)
        create = self._create_kw if accept_temperature else self._create
        self.messages = SimpleNamespace(create=create)

    def _create(self, *, model, max_tokens, messages, system=None, tools=None):
        return self._create_kw(model=model, max_tokens=max_tokens, messages=messages, system=system, tools=tools)

    def _create_kw(self, **payload):
        self.payloads.append(copy.deepcopy({k: v for k, v in payload.items() if v is not None}))
        item = self._responses.pop(0) if len(self._responses) > 1 else self._responses[0]
        if isinstance(item, Exception):
            raise item
        return item


@pytest.fixture()
def box(core_records, registry, checklist, mini_ctx):
    return ToolBox(core_records, registry, checklist, mini_ctx, AgentSettings(live_ifc=False))


# ----------------------------------------------------------------------------- OpenAI-compatible
def test_openai_multi_step_tool_loop(box):
    sdk = FakeOpenAISDK([
        oa_tool_response([("call_a", "check_all_records", "{}")]),
        oa_tool_response([("call_b", "check_inspection_record", '{"inspection_id": "T02"}'),
                          ("call_c", "get_checklist_item", '{"checklist_id": "FO-01"}')]),
        oa_text_response("T02 is a Hazard at O2. T05 is a Hazard at R2. T03 and T06 are Verification Required."),
    ])
    client = OpenAICompatibleClient(api_key=SECRET, model="gpt-test", sdk_client=sdk)
    res = run_agent("Check all records", box, client)
    assert res.ok and res.steps == 3 and res.stop_reason == "final"
    assert res.guardrail.passed and res.narrative.startswith("T02 is a Hazard")
    assert len(res.findings) == 6 and [t["name"] for t in res.tool_trace] == [
        "check_all_records", "check_inspection_record", "get_checklist_item"]
    first, third = sdk.payloads[0], sdk.payloads[2]
    assert first["model"] == "gpt-test" and first["tool_choice"] == "auto" and first["temperature"] == 0.0
    assert first["messages"][0]["role"] == "system" and first["messages"][1] == {"role": "user", "content": "Check all records"}
    assert all(t["type"] == "function" and set(t["function"]) == {"name", "description", "parameters"}
               for t in first["tools"])
    roles = [m["role"] for m in third["messages"]]
    assert roles == ["system", "user", "assistant", "tool", "assistant", "tool", "tool"]
    assistant = third["messages"][4]
    assert [c["id"] for c in assistant["tool_calls"]] == ["call_b", "call_c"]
    assert assistant["tool_calls"][0]["function"]["arguments"] == '{"inspection_id": "T02"}'
    assert [m["tool_call_id"] for m in third["messages"] if m["role"] == "tool"] == ["call_a", "call_b", "call_c"]


def test_openai_invalid_json_arguments_become_tool_error(box):
    sdk = FakeOpenAISDK([oa_tool_response([("x", "check_inspection_record", "{not json")]), oa_text_response("Done.")])
    res = run_agent("Check T02", box, OpenAICompatibleClient(api_key=SECRET, sdk_client=sdk))
    assert res.tool_trace[0]["ok"] is False and "invalid JSON arguments" in res.tool_trace[0]["summary"]
    assert "invalid JSON arguments" in sdk.payloads[1]["messages"][-1]["content"]  # the model is told


@pytest.mark.parametrize("finish, provider", [("length", "openai"), ("max_tokens", "anthropic")])
def test_truncated_reply_is_not_used_as_narrative(box, finish, provider):
    if provider == "openai":
        cut = ChatCompletion.model_validate({
            "id": "c", "object": "chat.completion", "created": 0, "model": "m",
            "choices": [{"index": 0, "finish_reason": finish, "message": {"role": "assistant", "content": "T02 is sa"}}]})
        client = OpenAICompatibleClient(api_key=SECRET, sdk_client=FakeOpenAISDK(
            [oa_tool_response([("a", "check_inspection_record", '{"inspection_id": "T02"}')]), cut]))
    else:
        client = AnthropicClient(api_key=SECRET, sdk_client=FakeAnthropicSDK([
            an_response([{"type": "tool_use", "id": "t1", "name": "check_inspection_record",
                          "input": {"inspection_id": "T02"}}], "tool_use"),
            an_response([{"type": "text", "text": "T02 is sa"}], finish)]))
    res = run_agent("Check T02", box, client)
    assert res.stop_reason == "truncated" and res.llm_narrative == "" and "T02 is a Hazard" in res.narrative
    assert any("token limit" in n for n in res.guardrail.notes)


def test_non_llm_exceptions_are_summarised_and_redacted(box):
    class Boom:
        provider, model = "openai", "b"

        def complete(self, *a):
            raise ValueError("bad key sk-proj-ABCDEFGHIJKLMNOP and Bearer abc.def\nheaders: {...}")

    res = run_agent("Check T02", box, Boom())
    assert res.error == "ValueError: bad key *** and ***" and not res.guardrail.passed


def test_first_json_is_balanced():
    from bimsafe.agent.llm import _first_json

    assert _first_json('Sure! {"condition":"uncovered","evidence":"see {photo}"} and {"x":1}')["evidence"] == "see {photo}"
    assert _first_json('x {bad} {"a": "b\\"}"}') == {"a": 'b"}'}
    with pytest.raises(ValueError):
        _first_json("[1, 2]")


def test_max_steps_stops_the_loop(box):
    sdk = FakeOpenAISDK([oa_tool_response([("x", "list_inspection_records", "{}")])])
    res = run_agent("loop forever", box, OpenAICompatibleClient(api_key=SECRET, sdk_client=sdk), max_steps=3)
    assert res.steps == 3 and res.stop_reason == "max_steps" and len(sdk.payloads) == 3
    assert any("max_steps=3" in n for n in res.guardrail.notes) and res.narrative


def test_sdk_errors_are_redacted_and_returned(box):
    sdk = FakeOpenAISDK([RuntimeError(f"Incorrect API key provided: {SECRET}")])
    res = run_agent("Check T02", box, OpenAICompatibleClient(api_key=SECRET, sdk_client=sdk))
    assert not res.ok and "OpenAI-compatible request failed (RuntimeError)" in res.error
    assert SECRET not in res.error and SECRET not in res.answer_markdown


def test_hallucinating_narrative_is_replaced(box):
    sdk = FakeOpenAISDK([oa_tool_response([("a", "check_inspection_record", '{"inspection_id": "T02"}')]),
                         oa_text_response("T02 is safe. T99 is also fine.")])
    res = run_agent("Check T02", box, OpenAICompatibleClient(api_key=SECRET, sdk_client=sdk))
    assert not res.guardrail.passed and res.guardrail.fallback_used
    assert res.llm_narrative == "T02 is safe. T99 is also fine." and "T99" not in res.narrative
    assert "T02 is a Hazard" in res.narrative and "Guardrail:" in res.answer_markdown


def test_openai_sdk_constructed_lazily_with_key_and_base_url(monkeypatch):
    import openai

    created = {}

    class FakeOpenAI:
        def __init__(self, **kw):
            created.update(kw)
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=lambda **p: oa_text_response("ok")))

    monkeypatch.setattr(openai, "OpenAI", FakeOpenAI)
    client = make_client("deepseek", api_key=SECRET)
    assert client.complete("sys", [Message(role="user", content="hi")], []).content == "ok"
    assert created["api_key"] == SECRET and created["base_url"] == "https://api.deepseek.com"
    assert client.model == "deepseek-flash" and SECRET not in repr(client)


# ----------------------------------------------------------------------------- Anthropic
def test_anthropic_multi_step_tool_loop(box):
    sdk = FakeAnthropicSDK([
        an_response([{"type": "text", "text": "Checking."},
                     {"type": "tool_use", "id": "toolu_1", "name": "check_inspection_record", "input": {"inspection_id": "T05"}},
                     {"type": "tool_use", "id": "toolu_2", "name": "get_bim_context", "input": {"location_id": "R2"}}],
                    "tool_use"),
        an_response([{"type": "tool_use", "id": "toolu_3", "name": "get_checklist_item", "input": {"checklist_id": "AR-01"}}],
                    "tool_use"),
        an_response([{"type": "text", "text": "T05 is a Hazard at R2; clear the route."}], "end_turn"),
    ])
    client = AnthropicClient(api_key=SECRET, model="claude-test", sdk_client=sdk, temperature=0.2)
    res = run_agent("T05 怎么处理", box, client)
    assert res.ok and res.steps == 3 and res.guardrail.passed and res.provider == "anthropic"
    assert [f["inspection_id"] for f in res.findings] == ["T05"]
    first, last = sdk.payloads[0], sdk.payloads[2]
    assert "temperature" not in first  # this SDK signature has no temperature parameter
    assert first["system"].startswith("You are the site-safety assistant")
    assert all(m["role"] in ("user", "assistant") for m in last["messages"])
    assert all(set(t) == {"name", "description", "input_schema"} for t in first["tools"])
    assistant, results = last["messages"][1], last["messages"][2]
    assert [b["type"] for b in assistant["content"]] == ["text", "tool_use", "tool_use"]
    assert results["role"] == "user" and [b["tool_use_id"] for b in results["content"]] == ["toolu_1", "toolu_2"]
    assert all(b["type"] == "tool_result" for b in results["content"])


def test_anthropic_passes_temperature_when_supported():
    sdk = FakeAnthropicSDK([an_response([{"type": "text", "text": "ok"}], "end_turn")], accept_temperature=True)
    AnthropicClient(api_key=SECRET, sdk_client=sdk, temperature=0.3).complete("s", [Message(role="user", content="x")], [])
    assert sdk.payloads[0]["temperature"] == 0.3


def test_anthropic_error_is_redacted(box):
    sdk = FakeAnthropicSDK([ConnectionError(f"bad key {SECRET}")])
    res = run_agent("Check T02", box, AnthropicClient(api_key=SECRET, sdk_client=sdk))
    assert "Anthropic request failed (ConnectionError)" in res.error and SECRET not in res.error


def test_tool_result_error_flag_and_merging():
    msgs = [Message(role="user", content="q"),
            Message(role="assistant", tool_calls=[ToolCall("a", "x", {}), ToolCall("b", "y", {})]),
            Message(role="tool", content='{"error": "nope"}', tool_call_id="a"),
            Message(role="tool", content='{"ok": 1}', tool_call_id="b")]
    out = to_anthropic_messages(msgs)
    assert len(out) == 3 and [b["type"] for b in out[1]["content"]] == ["tool_use", "tool_use"]
    assert out[2]["content"][0]["is_error"] is True and "is_error" not in out[2]["content"][1]


# ----------------------------------------------------------------------------- configuration
def test_keys_from_args_override_env_and_never_appear_in_repr(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "env-openai-key-0000")
    monkeypatch.setenv("OPENAI_MODEL", "env-model")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "env-anthropic-key-0000")
    assert make_client("openai")._api_key == "env-openai-key-0000" and make_client("openai").model == "env-model"
    assert make_client("openai", api_key="arg-key", model="m")._api_key == "arg-key"
    assert make_client("anthropic")._api_key == "env-anthropic-key-0000"
    assert "key-0000" not in repr(make_client("openai")) + repr(make_client("anthropic"))
    monkeypatch.setenv("DEEPSEEK_API_KEY", "env-deepseek-key-0000")
    assert {p["id"]: p["key_configured"] for p in available_providers()} == {
        "deepseek": True, "openai": True, "anthropic": True, "offline": True}
    assert [p["id"] for p in available_providers()] == ["deepseek", "openai", "anthropic", "offline"]


def test_missing_key_raises_llm_error(monkeypatch, box):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    res = run_agent("Check T02", box, make_client("openai"))
    assert "No API key" in res.error and res.stop_reason == "error"
    with pytest.raises(ValueError):
        make_client("unknown-provider")


def test_make_interpreter(registry, checklist, make_record):
    class Fake:
        provider, model = "openai", "x"

        def __init__(self, reply):
            self.reply = reply

        def complete(self, system, messages, tools):
            assert tools == [] and "allowed_conditions" in messages[0].content
            return LLMResponse(content=self.reply)

    assert make_interpreter(make_client("offline")) is None
    interp = make_interpreter(Fake('Sure: {"condition": "uncovered", "evidence": "plate slid off"}'), checklist)
    assert interp("floor_opening", "the plate slid off") == ("uncovered", "plate slid off")
    rec = make_record(observed_condition="the plate slid off")
    run = run_inspection([rec], registry, checklist, llm_interpreter=interp)
    assert (run.findings[0].status, run.findings[0].normalization_method) == ("Hazard", "llm")
    safe = make_interpreter(Fake('{"condition": "covered", "evidence": "the plate"}'), checklist)
    assert run_inspection([rec], registry, checklist, llm_interpreter=safe).findings[0].status == "Verification Required"
