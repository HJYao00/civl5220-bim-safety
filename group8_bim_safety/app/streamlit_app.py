"""Web app for the Group 8 BIM-linked safety-inspection agent (``streamlit run app/streamlit_app.py``).

Tabs: Overview · Run inspection · AI agent · Regulations · Reports · Evaluation. Works without an API key
(offline planner) and without IfcOpenShell (cached BIM context). Statuses and priorities always come from
the deterministic rules; the bundled extended sample is checked on load so every tab shows results.
"""
from __future__ import annotations

import hashlib
import inspect
import json
import sys
import tempfile
from datetime import date, datetime, time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

import pandas as pd  # noqa: E402
import streamlit as st  # noqa: E402

from bimsafe import __version__, bimctx, config  # noqa: E402
from bimsafe.agent import AgentSettings, ToolBox, make_client, make_interpreter, run_agent  # noqa: E402
from bimsafe.agent.agent import summarise_error  # noqa: E402
from bimsafe.agent.llm import client_ready  # noqa: E402
from bimsafe.checklist import load_checklist  # noqa: E402
from bimsafe.evaluation import evaluate, results_rows  # noqa: E402
from bimsafe.evaluation_report import metrics_table  # noqa: E402
from bimsafe.interfaces import interface_summary  # noqa: E402
from bimsafe.models import STATUS_HAZARD, STATUS_SAFE, STATUS_VERIFY  # noqa: E402
from bimsafe.normalize import normalize_condition  # noqa: E402
from bimsafe.pipeline import run_inspection, run_to_json  # noqa: E402
from bimsafe.presentation import (STATUS_COLORS, STATUS_TEXT_COLORS, findings_rows, matrix_rows,  # noqa: E402
                                  priority_css, priority_table_html, registry_table_rows, status_css, trace_chain,
                                  trace_rows)
from bimsafe.priority import action_list  # noqa: E402
from bimsafe.records import RecordsError, load_records, parse_timestamp  # noqa: E402
from bimsafe.regulatory import regulatory_matrix  # noqa: E402
from bimsafe.registry import load_registry  # noqa: E402
from bimsafe.report.csv_export import findings_csv_bytes  # noqa: E402
from bimsafe.report.pdf import pdf_bytes  # noqa: E402

DATASETS = {"Extended sample (E01–E30)": "extended", "Core sample (T01–T06)": "core",
            "Adversarial sample (A01–A27)": "adversarial", "Upload CSV": "upload"}
UPLOAD_HELP = ("Columns: inspection_id, location_id, timestamp, observed_condition (+ optional issue_type, note). "
               "Dates: YYYY-MM-DD HH:MM, ISO 8601, or DD/MM/YYYY HH:MM (Hong Kong day-first; 11/12/2026 = 11 Dec). "
               "UTF-8 or GBK.")
PROVIDERS = {"DeepSeek": "deepseek", "OpenAI-compatible (OpenAI, Qwen)": "openai", "Anthropic": "anthropic",
             "Offline planner (no API key)": "offline"}
DEFAULT_MODELS = {"deepseek": config.DEFAULT_DEEPSEEK_MODEL, "openai": config.DEFAULT_OPENAI_MODEL,
                  "anthropic": config.DEFAULT_ANTHROPIC_MODEL, "offline": ""}
KEY_ENV = {"deepseek": "DEEPSEEK_API_KEY", "openai": "OPENAI_API_KEY", "anthropic": "ANTHROPIC_API_KEY"}
EXAMPLES = ["What should we fix first?", "Check all records and summarise the hazards", "Check E07",
            "What is at location R2?", "Which corridors are blocked?", "Show the BIM context of O1", "检查所有记录",
            "E28 怎么处理"]
LABEL_COLOR = {STATUS_SAFE: "green", STATUS_HAZARD: "red", STATUS_VERIFY: "orange"}
FIGURE = config.DOCS_DIR / "figures" / "fig_architecture.png"
CSS = """<style>
.block-container, [data-testid="stMainBlockContainer"] {padding-top: 2.2rem !important}
.bs-head {padding: 0.2rem 0 0.6rem 0; border-bottom: 2px solid #1F3A5F; margin-bottom: 0.6rem}
.bs-title {font-size: 1.9rem !important; font-weight: 700; color: #1F3A5F; margin: 0; line-height: 1.25}
.bs-sub {color: #616161; margin: 0.1rem 0 0.5rem 0; font-size: 0.95rem}
.bs-table {border-collapse: collapse; width: 100%; font-size: 0.86rem; margin-bottom: 0.8rem}
.bs-table th {background: #1F3A5F; color: #FFFFFF; text-align: left; padding: 6px 8px; font-weight: 600}
.bs-table td {border-bottom: 1px solid #E0E0E0; padding: 6px 8px; vertical-align: top}
.bs-table tr:nth-child(even) td {background: #F7F9FB}
.bs-mono {font-family: monospace; font-size: 0.78rem; white-space: nowrap}
.bs-muted {color: #757575; font-size: 0.8rem}
.bs-table .bs-chip {white-space: nowrap}
.bs-badge {display: inline-block; padding: 2px 10px; margin: 0 6px 4px 0; border-radius: 12px; font-size: 0.8rem;
           background: #E8EEF5; color: #1F3A5F; font-weight: 600}
.bs-chip {display: inline-block; padding: 3px 10px; margin: 0 6px 6px 0; border-radius: 6px; font-weight: 600;
          font-size: 0.85rem}
.bs-tile {padding: 10px 14px; border-radius: 6px; font-weight: 700; text-align: center; font-size: 1.05rem}
</style>"""

st.set_page_config(page_title="Group 8 · BIM safety inspection", layout="wide")


def _stretch(fn) -> dict:
    """Full-width kwargs for this Streamlit version (``width="stretch"`` on new, ``use_container_width`` on old)."""
    width = inspect.signature(fn).parameters.get("width")
    return {"width": "stretch"} if width is not None and isinstance(width.default, str) else {"use_container_width": True}


WIDE_IMG, WIDE_DF = _stretch(st.image), _stretch(st.dataframe)


# ----------------------------------------------------------------------------- cached loading
def _mtime(path: Path) -> float:
    return path.stat().st_mtime if path.exists() else 0.0


@st.cache_data(show_spinner=False)
def load_static(_stamp: tuple) -> tuple:
    """Registry, checklist and BIM context (None if the cache file is missing)."""
    return load_registry(config.REGISTRY_CSV), load_checklist(config.CHECKLIST_JSON), bimctx.load_context()


@st.cache_data(show_spinner=False)
def load_dataset(name: str, data: bytes) -> list:
    return load_records(data)


@st.cache_data(show_spinner=False)
def plan_image(_ctx: dict | None, ctx_stamp: str, statuses_json: str) -> bytes | None:
    return bimctx.plan_png(_ctx, json.loads(statuses_json) or None)


@st.cache_data(show_spinner=False)
def report_pdf(_run, _ctx, _checklist, _registry, run_key: str, data_source: str) -> bytes:
    return pdf_bytes(_run, _ctx, _checklist, registry=_registry, data_source=data_source)


def _evaluation_key() -> str:
    """Cache key: answer key, checklist, records and the code itself (any change re-runs the evaluation)."""
    from bimsafe.evaluation import code_version, sha256_file

    files = [config.ANSWER_KEY_CSV, config.CHECKLIST_JSON, config.REGISTRY_CSV, *config.SAMPLE_SETS.values()]
    return hashlib.sha256("|".join([code_version()] + [sha256_file(f) for f in files]).encode()).hexdigest()


@st.cache_data(show_spinner=False)
def cached_evaluation(mode: str, _registry, _checklist, _ctx, code_key: str):
    """Answer-key evaluation (deterministic, so cached per mode and code version)."""
    return evaluate(config.SAMPLE_SETS, config.ANSWER_KEY_CSV, _registry, _checklist, _ctx, mode=mode)


@st.cache_data(show_spinner=False)
def offline_answer(request: str, data_key: str, as_of: str, max_age: float | None, _records, _registry, _checklist,
                   _ctx):
    """Offline planner answers are deterministic: cache them per request and data set."""
    settings = AgentSettings(as_of=datetime.fromisoformat(as_of) if as_of else None, max_age_hours=max_age,
                             live_ifc=False)
    return run_agent(request, ToolBox(_records, _registry, _checklist, _ctx, settings), make_client("offline"))


registry, checklist, ctx = load_static((_mtime(config.REGISTRY_CSV), _mtime(config.CHECKLIST_JSON),
                                        _mtime(config.BIM_CONTEXT_JSON)))
ctx_stamp = (ctx or {}).get("generated_at", "none")
LEVELS = checklist.priority_levels()


# ----------------------------------------------------------------------------- state and helpers
def default_provider() -> str:
    return "DeepSeek" if config.setting("DEEPSEEK_API_KEY") else "Offline planner (no API key)"


def apply_set_settings() -> None:
    """Use the answer-key report settings of the selected sample (core: none; others: 2026-11-21 18:00, 24 h)."""
    choice = DATASETS[st.session_state.dataset]
    as_of, max_age = config.SET_SETTINGS.get(choice, ("", None))
    dt = parse_timestamp(as_of) if as_of else None
    st.session_state.update(asof_on=dt is not None, max_age=float(max_age or 0.0))
    if dt is not None:
        st.session_state.update(asof_date=dt.date(), asof_time=dt.time())


def on_provider_change() -> None:
    st.session_state.model = DEFAULT_MODELS[PROVIDERS[st.session_state.provider]]


_provider0 = default_provider()
DEFAULTS = {"dataset": "Extended sample (E01–E30)", "asof_on": True, "asof_date": date(2026, 11, 21),
            "asof_time": time(18, 0), "max_age": 24.0, "llm_interp": False, "provider": _provider0,
            "model": DEFAULT_MODELS[PROVIDERS[_provider0]], "thinking": False, "example": EXAMPLES[0],
            "agent_request": EXAMPLES[0], "show_superseded": False, "eval_agent": True}
for _k, _v in DEFAULTS.items():  # widget defaults live in session state (callbacks may change them)
    st.session_state.setdefault(_k, _v)


def tile(status: str, text: str) -> str:
    bg, fg = STATUS_COLORS.get(status, "#9E9E9E"), STATUS_TEXT_COLORS.get(status, "#FFFFFF")
    return f"<div class='bs-tile' style='background:{bg};color:{fg}'>{text}</div>"


def chip(level: str, text: str) -> str:
    colour = LEVELS.get(level, {}).get("colour", "#9E9E9E")
    fg = "#212121" if level == "P3" else "#FFFFFF"
    return f"<span class='bs-chip' style='background:{colour};color:{fg}'>{text}</span>"


def styled(df: pd.DataFrame):
    """Status and priority chips (pandas < 2.1 uses applymap)."""
    sty = df.style
    apply = getattr(sty, "map", None) or sty.applymap
    if "Status" in df.columns:
        sty = apply(status_css, subset=["Status"])
        apply = getattr(sty, "map", None) or sty.applymap
    if "Priority" in df.columns:
        sty = apply(lambda v: priority_css(str(v).split(" ")[0], LEVELS), subset=["Priority"])
    return sty


def table(rows: list[dict], height: int | None = None) -> None:
    if not rows:
        st.caption("No rows.")
        return
    kwargs = {"height": height} if height else {}
    st.dataframe(styled(pd.DataFrame(rows)), hide_index=True, **WIDE_DF, **kwargs)


def settings_from_sidebar() -> tuple[datetime | None, float | None]:
    as_of = datetime.combine(st.session_state.asof_date, st.session_state.asof_time) if st.session_state.asof_on else None
    return as_of, (float(st.session_state.max_age) if st.session_state.max_age else None)


def provider_client(provider: str | None = None):
    p = provider or PROVIDERS[st.session_state.provider]
    if p == "offline":
        return make_client("offline")
    kwargs = {"thinking": bool(st.session_state.get("thinking"))} if p == "deepseek" else {}
    return make_client(p, api_key=st.session_state.get("api_key") or None, model=st.session_state.get("model") or None,
                       base_url=(st.session_state.get("base_url") or None) if p == "openai" else None, **kwargs)


def current_records() -> tuple[list, str, str]:
    """(records, label, sha256) of the selected dataset; records are [] when an upload is missing or invalid."""
    choice = DATASETS[st.session_state.dataset]
    if choice == "upload":
        up = st.session_state.get("upload")
        if up is None:
            return [], "no file uploaded", ""
        data, label = up.getvalue(), up.name
    else:
        path = config.SAMPLE_SETS[choice]
        data, label = path.read_bytes(), path.name
    digest = hashlib.sha256(data).hexdigest()
    try:
        return load_dataset(label, data), label, digest
    except RecordsError as exc:
        return [], f"invalid CSV: {exc}", digest
    except Exception as exc:  # unexpected parser errors must not crash the app
        return [], f"the file could not be read ({summarise_error(exc)})", digest


# ----------------------------------------------------------------------------- header and sidebar
meta = bimctx.context_metadata(ctx)
st.markdown(CSS, unsafe_allow_html=True)
st.markdown(
    "<div class='bs-head'><div class='bs-title'>BIM-linked Safety Inspection Agent</div>"
    "<div class='bs-sub'>CIVL 5220 · Group 8 · uncovered floor openings and blocked access routes on HKUST GGT 6/F, "
    "checked against the IFC model, the site-safety checklist and Hong Kong regulations. A competent person reviews "
    "every report.</div>"
    f"<span class='bs-badge'>Model {meta['source_ifc'] or config.MODEL_NAME}</span>"
    f"<span class='bs-badge'>Storey {meta['storey'] or config.STOREY}</span>"
    f"<span class='bs-badge'>Checklist v{checklist.version.split()[0]}</span>"
    "<span class='bs-badge'>Decisions: deterministic rules</span></div>", unsafe_allow_html=True)

with st.sidebar:
    st.header("Data source")
    st.markdown(f"- **Model file:** {meta['source_ifc'] or config.MODEL_NAME}\n- **Storey:** {meta['storey'] or config.STOREY}\n"
                f"- **Registry rows:** {len(registry)}\n- **Checklist version:** {checklist.version}\n"
                f"- **BIM context:** {('generated ' + meta['generated_at'][:10]) if ctx else 'not available'}\n"
                f"- **bimsafe:** {__version__}")
    st.header("Settings")
    st.checkbox("Apply as-of (report) time", key="asof_on",
                help="Records later than the as-of time (+5 min) are flagged; record age is measured from it.")
    st.date_input("As-of date", key="asof_date", format="YYYY-MM-DD")
    st.time_input("As-of time", key="asof_time")
    st.number_input("Max record age (h, 0 = off)", min_value=0.0, step=1.0, key="max_age")
    st.toggle("LLM interpretation of free text", key="llm_interp",
              help="Only for text the rules cannot classify; the LLM may escalate to Hazard but never sets Safe.")
    st.caption("Selecting a sample applies its evaluation settings. Missing, unclear or stale data is never Safe.")

as_of, max_age = settings_from_sidebar()
records, data_label, data_digest = current_records()
tab_overview, tab_run, tab_agent, tab_regs, tab_reports, tab_eval = st.tabs(
    ["Overview", "Run inspection", "AI agent", "Regulations", "Reports", "Evaluation"])

# ----------------------------------------------------------------------------- Run inspection (computed first)
interpreter, interp_warning = None, ""
if st.session_state.llm_interp:
    if PROVIDERS[st.session_state.provider] == "offline":
        interp_warning = "LLM interpretation needs an LLM provider (AI agent tab); running rules only."
    else:
        reason = client_ready(provider_client())
        interp_warning = f"LLM interpretation is on but cannot be used: {reason}. Running rules only." if reason else ""
        interpreter = None if reason else make_interpreter(provider_client(), checklist)
signature = (data_digest, str(as_of), max_age, interpreter is not None)
run_clicked = st.session_state.get("run_btn", False)
if records and (run_clicked or (interpreter is None and st.session_state.get("run_sig") != signature)):
    st.session_state.run = run_inspection(records, registry, checklist, ctx=ctx, as_of=as_of, max_age_hours=max_age,
                                          llm_interpreter=interpreter)
    st.session_state.run_sig, st.session_state.run_label = signature, data_label
if not records:  # never keep results of an earlier data set: the Reports tab must not offer stale reports
    st.session_state.run, st.session_state.run_sig = None, None
run = st.session_state.get("run")

with tab_overview:
    left, right = st.columns([1, 1.25])
    with left:
        st.subheader("How it works")
        st.markdown(
            "1. **Records** — inspection CSV (location ID, time, issue type, observed condition, note).\n"
            "2. **BIM link** — location ID → registry row → IFC GlobalId → BIM context (host slab, fall height, "
            "rooms served by a corridor).\n"
            "3. **Rules** — condition normalised to the checklist vocabulary; status and priority (P1–P4) decided "
            "deterministically.\n"
            "4. **Agent** — DeepSeek (or another LLM, or the offline planner) calls tools and explains; a guardrail "
            "requires each ID's exact status label and priority (whitelist per ID).\n"
            "5. **Reports** — priority action list, PDF, BCF 2.1 for BIM viewers, CSV, JSON; human sign-off.")
        st.subheader("Design principles")
        st.markdown("- Deterministic safety decisions — the LLM never sets a status or a priority.\n"
                    "- Safe only when the whole record (condition and note) is an explicit, un-negated safe "
                    "statement; otherwise Hazard or Verification Required.\n"
                    "- Traceability — record → registry → GlobalId → rule → regulation → action.\n"
                    "- BIM as the location reference; graceful degradation without API key or IfcOpenShell.")
    with right:
        if FIGURE.exists():
            st.image(str(FIGURE), caption="Data flow and system architecture", **WIDE_IMG)
        else:
            png = plan_image(ctx, ctx_stamp, "{}")
            if png:
                st.image(png, caption="6/F plan from the IFC model (registry locations labelled)", **WIDE_IMG)
    st.subheader("Interfaces")
    st.caption("User interface: the six tabs above. Data interfaces (full schemas in docs/INTERFACES.md):")
    table(interface_summary())
    st.subheader("BIM location registry (6/F)")
    table(registry_table_rows(registry, ctx))

with tab_run:
    c1, c2 = st.columns([1.4, 1])
    c1.radio("Inspection records", list(DATASETS), key="dataset", horizontal=True, on_change=apply_set_settings)
    if DATASETS[st.session_state.dataset] == "upload":
        c2.file_uploader("Inspection CSV (UTF-8 or GBK)", type=["csv"], key="upload", help=UPLOAD_HELP)
        c2.caption("Slash dates are read as DD/MM/YYYY (Hong Kong). Records dated in the future are flagged.")
    c2.button("Run inspection", type="primary", key="run_btn")
    if interp_warning:
        st.warning(interp_warning)
    if run is None:
        (st.error if data_label.startswith(("invalid", "the file")) else st.info)(f"No records to check ({data_label}).")
    else:
        if st.session_state.get("run_sig") != signature:
            st.warning("Settings changed: press **Run inspection** to apply them (LLM interpretation is on).")
        cur = run.summary["current_by_status"]
        cols = st.columns(5)
        for col, s in zip(cols, (STATUS_HAZARD, STATUS_VERIFY, STATUS_SAFE)):
            col.markdown(tile(s, f"{cur[s]} {s}"), unsafe_allow_html=True)
        cols[3].metric("Records checked", run.summary["total"])
        cols[4].metric("Superseded", run.summary["superseded"])
        st.caption(f"Data: {st.session_state.get('run_label')} · as-of: {as_of or 'not set'} · max age: "
                   f"{max_age or 'off'} h · counts are current records")
        st.subheader("Priority action list")
        actions = action_list(run.findings, checklist)
        by_level = run.summary["current_by_priority"]
        st.markdown("".join(chip(p, f"{p} {LEVELS[p]['label']}: {by_level.get(p, 0)}") for p in ("P1", "P2", "P3", "P4")),
                    unsafe_allow_html=True)
        st.caption(" · ".join(f"**{p}** {LEVELS[p]['response']}" for p in ("P1", "P2", "P3", "P4")))
        if actions:
            st.markdown(priority_table_html(actions, LEVELS), unsafe_allow_html=True)
        else:
            st.success("No open items: every current record is Safe.")
        g1, g2 = st.columns([1, 1.3])
        with g1:
            st.subheader("Current status by location")
            table([{"Location": k, "Name": registry[k].name, "Status": v} for k, v in run.location_status.items()])
        with g2:
            png = plan_image(ctx, ctx_stamp, json.dumps(run.location_status, sort_keys=True))
            if png:
                st.image(png, caption="6/F plan coloured by current status", **WIDE_IMG)
        st.subheader("All findings")
        show_old = st.checkbox("Show superseded records", key="show_superseded")
        rows = [f.to_dict() for f in run.findings]
        table(findings_rows(rows, show_old))
        st.subheader("Traceability")
        st.caption("Record → registry row → IFC GlobalId → BIM context → rule → checklist → action → priority")
        by_id = {r.inspection_id: r for r in records}
        for f in sorted((f for f in rows if show_old or f["is_current"]), key=lambda f: (not f["rank"], f["rank"])):
            label = (f"{f['inspection_id']} · {f['location_id'] or 'no location'} · :{LABEL_COLOR[f['status']]}"
                     f"[{f['status']}] · {f['priority']}")
            with st.expander(label + ("" if f["is_current"] else " · superseded")):
                chain = trace_chain(f, registry, checklist, ctx)
                rec = by_id.get(f["inspection_id"])
                if rec is not None and f["issue_type"]:
                    norm = normalize_condition(f["issue_type"], rec.observed_condition, rec.note, checklist)
                    cues = ", ".join(f"'{c.phrase}' → {c.condition or 'dropped'}" + (f" (negated by '{c.negator}')"
                                     if c.negated else "") for c in norm.cues) or "none"
                    extra = f" · doubt: {', '.join(norm.doubt_hits)}" if norm.doubt_hits else ""
                    chain.insert(5, ("5a Text evidence", f"scanned {norm.source or '-'}: '{norm.scanned_text}' · "
                                                         f"cues: {cues}{extra}"))
                st.table(pd.DataFrame(chain, columns=["Step", "Detail"]).set_index("Step"))

with tab_agent:
    p1, p2 = st.columns([1, 2])
    p1.selectbox("Provider", list(PROVIDERS), key="provider", on_change=on_provider_change)
    provider = PROVIDERS[st.session_state.provider]
    if provider != "offline":
        k1, k2, k3 = p2.columns(3)
        k1.text_input("API key", type="password", key="api_key", placeholder=f"empty = {KEY_ENV[provider]} / .env",
                      help="Used only for this session; never written to disk.")
        k2.text_input("Model", key="model", placeholder=DEFAULT_MODELS[provider])
        if provider == "openai":
            k3.text_input("Base URL", key="base_url", placeholder="empty = OpenAI / OPENAI_BASE_URL",
                          help="Qwen: https://dashscope.aliyuncs.com/compatible-mode/v1")
        elif provider == "deepseek":
            k3.checkbox("Thinking mode", key="thinking", help="Off by default; when on, reasoning_content is re-sent.")
    else:
        p2.caption("The offline planner runs the same tool loop with scripted planning and a templated answer; "
                   "its answers are cached.")
    st.selectbox("Example requests", EXAMPLES, key="example",
                 on_change=lambda: st.session_state.update(agent_request=st.session_state.example))
    request = st.text_area("Request", key="agent_request", height=80)
    ask = st.button("Ask the agent", type="primary", key="agent_btn")
    fallback = st.session_state.pop("force_offline", False)
    if (ask or fallback) and records:
        with st.spinner("Agent working…"):
            try:
                if fallback or provider == "offline":
                    result = offline_answer(request, data_digest, as_of.isoformat() if as_of else "", max_age, records,
                                            registry, checklist, ctx)
                else:
                    toolbox = ToolBox(records, registry, checklist, ctx,
                                      AgentSettings(as_of=as_of, max_age_hours=max_age, records_label=data_label))
                    result = run_agent(request, toolbox, provider_client())
            except Exception as exc:  # client construction errors (e.g. unknown provider)
                result = None
                st.session_state.agent_error = summarise_error(exc)
        if result is not None:
            st.session_state.agent_result, st.session_state.agent_error = result, result.error
    res = st.session_state.get("agent_result")
    if st.session_state.get("agent_error"):
        st.error(f"The model call failed: {st.session_state.agent_error}")
        st.info("Check the API key / model / base URL, or run the same request with the offline planner (no key).")
        st.button("Run with the offline planner", key="agent_offline_btn",
                  on_click=lambda: st.session_state.update(force_offline=True))
    if res is not None:
        st.caption(f"Provider: {res.provider} ({res.model}) · steps: {res.steps} · tool calls: {len(res.tool_trace)} · "
                   f"data: {data_label}")
        if not res.error and res.guardrail.passed and not res.guardrail.fallback_used:
            st.success("Guardrail: no contradiction with the tool results was found. The tables below are "
                       "authoritative.")
        elif not res.error:
            st.warning("Guardrail: the narrative was replaced by the deterministic summary.\n\n- "
                       + "\n- ".join(res.guardrail.issues or res.guardrail.notes))
        st.markdown(res.answer_markdown)
        if res.tool_trace:
            with st.expander(f"Tool-call trace ({len(res.tool_trace)} calls)", expanded=True):
                table(trace_rows(res.tool_trace))

with tab_regs:
    st.subheader("Regulatory traceability matrix")
    st.caption(checklist.jurisdiction_note)
    table(matrix_rows(regulatory_matrix(checklist)))
    st.subheader("Checklist items and sources")
    for cid in checklist.item_ids():
        item = checklist.item(cid)
        with st.expander(f"{cid} — {item.get('title', '')}", expanded=False):
            st.markdown(f"**Requirement.** {item.get('requirement', '')}\n\n**Decision rule.** {item.get('decision_rule', '')}")
            st.markdown("\n".join(f"- **{s['ref']}** — {s['title']}; {s['section']}. [{s['url']}]({s['url']})"
                                  for s in item.get("sources", [])))
    if checklist.override_hazard_note:
        st.info(f"**Inadequate cover materials.** {checklist.override_hazard_note}")
    st.subheader("Priority levels")
    info = checklist.priority_info()
    table([{"Priority": r["level"], "Label": LEVELS.get(r["level"], {}).get("label", ""),
            "Response": LEVELS.get(r["level"], {}).get("response", ""), "When": r["when"], "Why": r["why"]}
           for r in info.get("rules", [])])
    st.caption(f"Ranking: {info.get('ranking', '')} {info.get('note', '')}")

with tab_reports:
    if run is None:
        st.info("Run an inspection first.")
    else:
        run_json = run_to_json(run)
        key = hashlib.sha256(run_json.encode()).hexdigest()
        label = st.session_state.get("run_label", "records")
        st.subheader("Downloads")
        st.markdown(f"Reports for **{label}** · {run.summary['total']} findings · as-of {run.as_of or 'not set'}")
        d1, d2, d3, d4 = st.columns(4)
        d1.download_button("Findings CSV", findings_csv_bytes(run.findings), "findings.csv", "text/csv", key="dl_csv")
        d2.download_button("PDF report", report_pdf(run, ctx, checklist, registry, key, label), "inspection_report.pdf",
                           "application/pdf", key="dl_pdf")
        d4.download_button("Run JSON", run_json.encode("utf-8"), "inspection_run.json", "application/json", key="dl_json")
        try:
            from bimsafe.report.bcf import export_bcf
        except Exception:
            export_bcf = None
        if export_bcf is None or ctx is None:
            d3.info("BCF export not available (needs the BCF module and the BIM context).")
        else:
            try:
                with tempfile.TemporaryDirectory() as tmp:
                    path = export_bcf([f.to_dict() for f in run.findings], ctx, Path(tmp) / "issues.bcfzip")
                    d3.download_button("BCF 2.1 issues", Path(path).read_bytes(), "issues.bcfzip", "application/zip",
                                       key="dl_bcf")
            except Exception as exc:
                d3.warning(f"BCF export failed: {type(exc).__name__}")
        open_items = len(run.ranked())
        st.subheader("What each report contains")
        table([
            {"Report": "PDF report", "File": "inspection_report.pdf",
             "Contents": "summary tiles, priority action list, 6/F plan by status, all findings, traceability of open "
                         "items, regulatory matrix, checklist sources, human sign-off, limitations"},
            {"Report": "BCF 2.1 issues", "File": "issues.bcfzip",
             "Contents": f"{open_items} topics (one per open finding) with priority, IFC GlobalId selection, camera "
                         "and plan snapshot; opens in BIMcollab / Solibri / BIMvision"},
            {"Report": "Findings CSV", "File": "findings.csv",
             "Contents": f"{run.summary['total']} rows x {len(run.findings[0].to_dict()) if run.findings else 0} fields "
                         "(status, priority, rank, GlobalId, action …); Excel-safe UTF-8"},
            {"Report": "Run JSON", "File": "inspection_run.json",
             "Contents": "inputs, summary, location status and all findings (deterministic, sorted keys)"}])
        st.subheader("Top of the priority action list")
        top = action_list(run.findings, checklist)[:5]
        if top:
            st.markdown(priority_table_html(top, LEVELS), unsafe_allow_html=True)

with tab_eval:
    st.subheader("Evaluation against the answer key")
    st.markdown("Scores the pipeline (and optionally the offline agent) against `data/answer_key.csv` "
                "(core: no as-of; extended and adversarial: as-of 2026-11-21 18:00, max age 24 h).")
    with_agent = st.checkbox("Include agent mode (offline planner)", key="eval_agent")
    if st.button("Re-run evaluation", key="eval_btn"):
        cached_evaluation.clear()
    with st.spinner("Evaluating all sample sets…"):
        st.session_state.evaluation = cached_evaluation("both" if with_agent else "pipeline", registry, checklist, ctx,
                                                        _evaluation_key())
    ev = st.session_state.get("evaluation")
    if ev is not None:
        o = ev.metrics["overall"]
        m1, m2, m3, m4, m5 = st.columns(5)
        m1.markdown(tile(STATUS_SAFE if o["false_safe"] == 0 else STATUS_HAZARD, f"False Safe: {o['false_safe']}"),
                    unsafe_allow_html=True)
        m2.metric("All six fields correct", f"{o['all_fields_count']}/{o['n']}")
        m3.metric("Priority accuracy", f"{o['priority_ok_rate']:.0%}")
        m4.metric("Verification recall", f"{o['verification_recall']:.0%}")
        m5.metric("False alarms", o["false_alarm"])
        st.markdown(metrics_table(ev.metrics))
        cases = pd.DataFrame(results_rows(ev))
        shown = pd.DataFrame({"Case": cases["case_id"], "Set": cases["set"], "Mode": cases["mode"],
                              "Expected": cases["expected_status"], "Got": cases["got_status"],
                              "Expected priority": cases["expected_priority"], "Priority": cases["got_priority"],
                              "Reason": cases["got_reason_code"],
                              "Result": cases["all_fields_ok"].map({True: "PASS", False: "FAIL"})})
        st.dataframe(styled(shown), hide_index=True, **WIDE_DF)
        st.caption(f"Code sha256 {ev.metadata['code_sha256'][:12]} · Python {ev.metadata['python']} · {ev.metadata['date']}")
