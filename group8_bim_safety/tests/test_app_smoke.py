"""Smoke test of the Streamlit app with streamlit.testing (no API key, no network)."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from bimsafe import config

AppTest = pytest.importorskip("streamlit.testing.v1").AppTest
APP = str(config.PROJECT_ROOT / "app" / "streamlit_app.py")


@pytest.fixture()
def app(monkeypatch):
    for var in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_BASE_URL", "DEEPSEEK_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    at = AppTest.from_file(APP, default_timeout=90)
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    return at


def test_app_loads_without_api_key(app):
    assert [t.label for t in app.tabs] == ["Overview", "Run inspection", "AI agent", "Regulations", "Reports",
                                           "Evaluation"]
    assert any("BIM-linked Safety Inspection Agent" in m.value for m in app.markdown)
    assert app.session_state["provider"] == "Offline planner (no API key)"
    run = app.session_state["run"]  # extended sample checked on load with its evaluation settings
    assert run.summary["total"] == 30 and run.as_of is not None and run.ranked()[0].inspection_id == "E07"


def test_run_inspection_on_extended_sample(app):
    """The extended sample is checked on load with its evaluation settings (screenshots need no click)."""
    app.button(key="run_btn").click().run()
    assert not app.exception, [e.value for e in app.exception]
    run = app.session_state["run"]
    assert run.summary["total"] == 30 and run.as_of is not None and run.summary["superseded"] == 18
    assert sum("·" in e.label for e in app.expander) == 12  # one traceability expander per current finding
    app.checkbox(key="show_superseded").check().run()
    assert sum(" · :" in e.label for e in app.expander) == 30


def test_adversarial_sample_and_upload_without_file_clears_results(app):
    app.radio(key="dataset").set_value("Adversarial sample (A01–A27)").run()
    assert not app.exception and app.session_state["run"].summary["total"] == 27
    app.radio(key="dataset").set_value("Upload CSV").run()
    assert not app.exception and app.session_state["run"] is None  # Reports tab cannot offer stale files
    assert any("Run an inspection first" in i.value for i in app.info)


def test_llm_interpretation_without_key_warns(app):
    app.selectbox(key="provider").set_value("Anthropic").run()
    app.toggle(key="llm_interp").set_value(True).run()
    assert not app.exception
    assert any("cannot be used" in w.value and "ANTHROPIC_API_KEY" in w.value for w in app.warning)


def test_agent_tab_offline(app):
    app.selectbox(key="example").set_value("Which corridors are blocked?").run()
    app.button(key="agent_btn").click().run()
    assert not app.exception, [e.value for e in app.exception]
    res = app.session_state["agent_result"]
    assert res.provider == "offline" and res.guardrail.passed and "Tool calls" in res.answer_markdown


def test_agent_provider_error_is_shown_and_offline_fallback_works(app, monkeypatch):
    from bimsafe.agent import llm

    def failing_sdk(self):
        def create(**payload):
            raise ConnectionError("network unreachable")
        return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))

    monkeypatch.setattr(llm.OpenAICompatibleClient, "_client", failing_sdk)
    app.selectbox(key="provider").set_value("OpenAI-compatible (OpenAI, Qwen)").run()
    app.button(key="agent_btn").click().run()
    assert not app.exception and any("network unreachable" in e.value for e in app.error)
    app.button(key="agent_offline_btn").click().run()
    assert not app.exception and app.session_state["agent_result"].provider == "offline"


def test_evaluation_tab(app):
    """The evaluation is shown on load (cached) and can be re-run."""
    o = app.session_state["evaluation"].metrics["overall"]
    assert o["false_safe"] == 0 and o["all_fields_count"] == o["n"] == 126 and o["priority_ok_rate"] == 1.0
    app.button(key="eval_btn").click().run()
    assert not app.exception, [e.value for e in app.exception]


def test_core_sample_applies_its_settings_and_priority_list_is_shown(app):
    app.radio(key="dataset").set_value("Core sample (T01–T06)").run()
    assert not app.exception
    run = app.session_state["run"]
    assert run.as_of is None and app.session_state["max_age"] == 0.0 and run.summary["total"] == 6
    assert [f.inspection_id for f in run.ranked()] == ["T02", "T05", "T03", "T06"]
    assert any(s.value == "Priority action list" for s in app.subheader)


def test_regulations_tab_and_header(app):
    assert any(s.value == "Regulatory traceability matrix" for s in app.subheader)
    assert any("Model HKUST_GGTv3.ifc" in m.value for m in app.markdown)


def test_deepseek_is_default_provider_when_key_is_set(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test-0000000000")
    at = AppTest.from_file(APP, default_timeout=90)
    at.run()
    assert not at.exception and at.session_state["provider"] == "DeepSeek"
    assert at.session_state["model"] == "deepseek-flash" and at.session_state["thinking"] is False
