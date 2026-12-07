"""DeepSeek provider (SPEC §13.3) with a fake OpenAI SDK client; .env handling; keys never logged."""
from __future__ import annotations

import copy
import logging
from types import SimpleNamespace

import pytest
from openai.types.chat import ChatCompletion

from bimsafe import config
from bimsafe.agent import AgentSettings, ToolBox, run_agent
from bimsafe.agent.llm import DeepSeekClient, client_ready, make_client

KEY = "sk-deepseek-SECRET-123456789"


def completion(content=None, calls=None, reasoning=None, finish="stop"):
    msg = {"role": "assistant", "content": content}
    if calls:
        msg["tool_calls"] = [{"id": i, "type": "function", "function": {"name": n, "arguments": a}} for i, n, a in calls]
    if reasoning is not None:
        msg["reasoning_content"] = reasoning
    return ChatCompletion.model_validate({"id": "x", "object": "chat.completion", "created": 0, "model": "deepseek-flash",
                                          "choices": [{"index": 0, "finish_reason": finish, "message": msg}]})


class FakeSDK:
    def __init__(self, responses):
        self.payloads, self.responses = [], list(responses)
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(self, **payload):
        self.payloads.append(copy.deepcopy(payload))
        return self.responses.pop(0)


@pytest.fixture()
def box(core_records, registry, checklist):
    return ToolBox(core_records, registry, checklist, None, AgentSettings(live_ifc=False))


def test_defaults_and_thinking_disabled_by_default(box, monkeypatch):
    for var in ("DEEPSEEK_API_KEY", "DEEPSEEK_MODEL", "DEEPSEEK_BASE_URL"):
        monkeypatch.delenv(var, raising=False)
    sdk = FakeSDK([completion(calls=[("c1", "check_inspection_record", '{"inspection_id": "T02"}')]),
                   completion("T02 is a Hazard (P1 Immediate) at O2.")])
    client = make_client("deepseek", api_key=KEY, sdk_client=sdk)
    assert isinstance(client, DeepSeekClient) and client.model == "deepseek-flash"
    assert client.base_url == "https://api.deepseek.com"
    res = run_agent("Check T02", box, client)
    assert res.ok and res.guardrail.passed and res.provider == "deepseek"
    for p in sdk.payloads:
        assert p["extra_body"] == {"thinking": {"type": "disabled"}} and p["model"] == "deepseek-flash"
        assert all("reasoning_content" not in m for m in p["messages"])


def test_thinking_mode_resends_reasoning_content(box):
    sdk = FakeSDK([completion(calls=[("c1", "check_inspection_record", '{"inspection_id": "T05"}')], reasoning="R1"),
                   completion(calls=[("c2", "get_checklist_item", '{"checklist_id": "AR-01"}')], reasoning="R2"),
                   completion("T05 is a Hazard (P2 Urgent) at R2.", reasoning="R3")])
    client = make_client("deepseek", api_key=KEY, thinking=True, sdk_client=sdk)
    res = run_agent("T05 怎么处理", box, client)
    assert res.ok and res.steps == 3
    assert sdk.payloads[0]["extra_body"] == {"thinking": {"type": "enabled"}} and "temperature" not in sdk.payloads[0]
    assistants = [m for m in sdk.payloads[2]["messages"] if m["role"] == "assistant"]
    assert [m["reasoning_content"] for m in assistants] == ["R1", "R2"]


def test_environment_and_dotenv(monkeypatch, tmp_path):
    for var in ("DEEPSEEK_API_KEY", "DEEPSEEK_MODEL", "DEEPSEEK_BASE_URL"):
        monkeypatch.delenv(var, raising=False)
    env = tmp_path / ".env"
    env.write_text('# local keys\nexport DEEPSEEK_API_KEY="sk-from-dotenv-0001"\nDEEPSEEK_MODEL=deepseek-pro  # comment\n'
                   "BAD LINE\n", encoding="utf-8")
    monkeypatch.setattr(config, "ENV_FILE", env)
    client = make_client("deepseek")
    assert client._api_key == "sk-from-dotenv-0001" and client.model == "deepseek-pro"
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-from-environment-02")
    monkeypatch.setenv("DEEPSEEK_BASE_URL", "https://proxy.example/v1")
    client = make_client("deepseek")
    assert client._api_key == "sk-from-environment-02" and client.base_url == "https://proxy.example/v1"
    assert make_client("deepseek", api_key="sk-arg-0003")._api_key == "sk-arg-0003"
    assert config.parse_env_text("A='x y'\nexport B=2\n#C=3\nD=v # c\n") == {"A": "x y", "B": "2", "D": "v"}


def test_missing_key_is_reported_not_raised(monkeypatch, box):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    client = make_client("deepseek")
    assert "DEEPSEEK_API_KEY" in client_ready(client)
    res = run_agent("Check T02", box, client)
    assert "DEEPSEEK_API_KEY" in res.error and res.stop_reason == "error"


def test_key_is_never_logged_or_shown(box, caplog):
    class Boom(FakeSDK):
        def create(self, **payload):
            raise RuntimeError(f"401 Authentication Fails, key {KEY} invalid")

    caplog.set_level(logging.DEBUG)
    client = make_client("deepseek", api_key=KEY, sdk_client=Boom([]))
    res = run_agent("Check T02", box, client)
    assert "DeepSeek request failed" in res.error and KEY not in res.error and KEY not in res.answer_markdown
    assert KEY not in caplog.text and KEY not in repr(client)


def test_run_evaluation_deepseek_without_key_exits_2(monkeypatch, capsys, tmp_path):
    import importlib.util

    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    spec = importlib.util.spec_from_file_location("run_evaluation", config.PROJECT_ROOT / "scripts" / "run_evaluation.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.main(["--mode", "agent", "--provider", "deepseek", "--set", "core", "--out", str(tmp_path)]) == 2
    assert "DEEPSEEK_API_KEY" in capsys.readouterr().err
