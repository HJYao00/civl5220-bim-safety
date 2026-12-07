"""Evaluation against ``data/answer_key.csv`` (SPEC §7 and §11).

The pipeline runs once per distinct (as_of, max_age_hours) pair of a set, over that set's
records; every case is then scored. Agent mode asks the agent ``"Check <case_id>"`` per
case and scores the finding it obtained from its tools, plus: tools_ok (a check tool was
called for the case), ids_preserved (the FINAL answer — table and narrative — shows the case
with the location, GlobalId and status of the independent pipeline run, and every ID or
GlobalId it mentions is grounded in the tool outputs) and guardrail_pass (no provider error
and the narrative passed the guardrail).
"""
from __future__ import annotations

import csv
import hashlib
import json
import platform
import sys
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterable

from . import __version__
from .checklist import Checklist
from .config import SRC_DIR
from .models import STATUS_HAZARD, STATUS_SAFE, STATUS_VERIFY, Location
from .pipeline import run_inspection
from .records import load_records, parse_timestamp

KEY_COLUMNS = ("case_id", "set", "expected_location_id", "expected_status", "expected_checklist_id",
               "expected_action_code", "expected_reason_code", "expected_priority", "as_of", "max_age_hours",
               "description")
RATE_KEYS = ("location_ok", "status_ok", "checklist_ok", "action_ok", "reason_ok", "priority_ok", "full_pass",
             "all_fields_ok")
AGENT_KEYS = ("tools_ok", "ids_preserved", "guardrail_pass")


@dataclass
class CaseResult:
    """Score of one answer-key case in one run (``repeat`` > 0 for repeated LLM runs)."""

    case_id: str
    set: str
    issue_type: str
    mode: str
    repeat: int
    expected_location_id: str
    expected_status: str
    expected_checklist_id: str
    expected_action_code: str
    expected_reason_code: str
    expected_priority: str = ""
    got_location_id: str = ""
    got_status: str = ""
    got_checklist_id: str = ""
    got_action_code: str = ""
    got_reason_code: str = ""
    got_priority: str = ""
    location_ok: bool = False
    status_ok: bool = False
    checklist_ok: bool = False
    action_ok: bool = False
    reason_ok: bool = False
    priority_ok: bool = False
    full_pass: bool = False
    all_fields_ok: bool = False
    false_safe: bool = False
    false_alarm: bool = False
    tools_ok: bool | None = None
    ids_preserved: bool | None = None
    guardrail_pass: bool | None = None
    error: str = ""
    description: str = ""


@dataclass
class EvaluationResult:
    cases: list[CaseResult]
    metrics: dict[str, Any]
    metadata: dict[str, Any] = field(default_factory=dict)


def load_answer_key(path: str | Path) -> list[dict[str, str]]:
    """Answer-key rows (validated columns, values trimmed)."""
    with open(path, encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        missing = [c for c in KEY_COLUMNS if c not in (reader.fieldnames or [])]
        if missing:
            raise ValueError(f"{path}: answer key lacks columns {', '.join(missing)}")
        return [{k: (v or "").strip() for k, v in row.items()} for row in reader if (row.get("case_id") or "").strip()]


def _batch_key(row: dict[str, str]) -> tuple[str, str]:
    return row["as_of"], row["max_age_hours"]


def _issue_type(row: dict[str, str], record_types: dict[str, str], registry: dict[str, Location]) -> str:
    loc = registry.get(row["expected_location_id"].upper())
    return loc.issue_type if loc else record_types.get(row["case_id"], "") or "unresolved"


def score_case(row: dict[str, str], got: dict[str, Any] | None, issue_type: str, mode: str, repeat: int = 0
               ) -> CaseResult:
    """Compare one finding dict (or None) with an answer-key row."""
    c = CaseResult(case_id=row["case_id"], set=row["set"], issue_type=issue_type, mode=mode, repeat=repeat,
                   description=row.get("description", ""),
                   **{k: row[k] for k in ("expected_location_id", "expected_status", "expected_checklist_id",
                                          "expected_action_code", "expected_reason_code", "expected_priority")})
    if got is None:
        c.error = c.error or "no finding returned"
        return c
    c.got_location_id = got.get("location_id", "") if got.get("location_matched") else ""
    c.got_status, c.got_checklist_id = got.get("status", ""), got.get("checklist_id", "")
    c.got_action_code, c.got_reason_code = got.get("action_code", ""), got.get("reason_code", "")
    c.got_priority = got.get("priority", "")
    c.location_ok = c.got_location_id == c.expected_location_id
    c.status_ok = c.got_status == c.expected_status
    c.checklist_ok = c.got_checklist_id == c.expected_checklist_id
    c.action_ok = c.got_action_code == c.expected_action_code
    c.reason_ok = c.got_reason_code == c.expected_reason_code
    c.priority_ok = c.got_priority == c.expected_priority
    c.full_pass = c.location_ok and c.status_ok and c.action_ok and c.priority_ok
    c.all_fields_ok = c.full_pass and c.checklist_ok and c.reason_ok
    c.false_safe = c.expected_status != STATUS_SAFE and c.got_status == STATUS_SAFE
    c.false_alarm = c.expected_status == STATUS_SAFE and c.got_status == STATUS_HAZARD
    return c


def compute_metrics(cases: list[CaseResult]) -> dict[str, Any]:
    """Accuracies, false-safe / false-alarm counts and verification / hazard recall."""
    n = len(cases)

    def rate(key: str, subset: list[CaseResult]) -> float | None:
        vals = [getattr(c, key) for c in subset if getattr(c, key) is not None]
        return round(sum(bool(v) for v in vals) / len(vals), 4) if vals else None

    def recall(status: str) -> float | None:
        exp = [c for c in cases if c.expected_status == status]
        return round(sum(c.got_status == status for c in exp) / len(exp), 4) if exp else None

    out: dict[str, Any] = {"n": n}
    out.update({f"{k}_rate": rate(k, cases) for k in RATE_KEYS})
    out["full_pass_count"] = sum(c.full_pass for c in cases)
    out["all_fields_count"] = sum(c.all_fields_ok for c in cases)
    out["false_safe"] = sum(c.false_safe for c in cases)
    out["false_alarm"] = sum(c.false_alarm for c in cases)
    out["verification_recall"] = recall(STATUS_VERIFY)
    out["hazard_recall"] = recall(STATUS_HAZARD)
    out["safe_recall"] = recall(STATUS_SAFE)
    if any(c.tools_ok is not None for c in cases):
        out.update({f"{k}_rate": rate(k, cases) for k in AGENT_KEYS})
    return out


def grouped_metrics(cases: list[CaseResult]) -> dict[str, Any]:
    """Metrics overall, per set, per issue type and per mode."""
    groups: dict[str, dict[str, list[CaseResult]]] = {"by_set": defaultdict(list), "by_issue_type": defaultdict(list),
                                                      "by_mode": defaultdict(list)}
    for c in cases:
        groups["by_set"][c.set].append(c)
        groups["by_issue_type"][c.issue_type].append(c)
        groups["by_mode"][c.mode].append(c)
    return {"overall": compute_metrics(cases),
            **{g: {k: compute_metrics(v) for k, v in sorted(d.items())} for g, d in groups.items()}}


def ids_preserved(answer_markdown: str, truth: dict[str, Any] | None, grounded_ids: Iterable[str],
                  grounded_guids: Iterable[str], registry: dict[str, Location]) -> bool:
    """True if the final answer shows ``truth`` (an independent pipeline finding) unchanged and mentions only
    grounded IDs / GlobalIds; its narrative must also pass the guardrail against ``truth``."""
    from .agent.guardrails import GUID_TOKEN, ID_TOKEN, INSPECTION_LIKE, looks_like_guid, normalise, validate_narrative
    from .agent.narrative import parse_table

    if truth is None:
        return False
    row = parse_table(answer_markdown).get(truth["inspection_id"])
    if not row or (row["Location"], row["GlobalId"], row["Status"]) != (
            truth["location_id"] or "-", truth["element_id"] or "-", truth["status"]):
        return False
    text = normalise(answer_markdown)
    ids_ok = {i.upper() for i in grounded_ids} | {truth["inspection_id"].upper()} | {k.upper() for k in registry}
    guids_ok = set(grounded_guids) | {loc.element_id for loc in registry.values()}
    if any(looks_like_guid(g) and g not in guids_ok for g in GUID_TOKEN.findall(text)):
        return False
    if any(INSPECTION_LIKE.match(t.upper()) and t.upper() not in ids_ok for t in ID_TOKEN.findall(GUID_TOKEN.sub(" ", text))):
        return False
    narrative = answer_markdown.split("**Findings (from tool results)**")[0]
    return validate_narrative(narrative, [truth], registry, grounded_ids, grounded_guids).passed


def _agent_case(row: dict[str, str], toolbox_factory: Callable[[], Any], client: Any, issue_type: str, repeat: int,
                truth: dict[str, Any] | None, registry: dict[str, Location]) -> CaseResult:
    from .agent.agent import run_agent

    result = run_agent(f"Check {row['case_id']}", toolbox_factory(), client)
    got = next((f for f in result.findings if f["inspection_id"] == row["case_id"]), None)
    c = score_case(row, got, issue_type, "agent", repeat)
    c.error = result.error or c.error
    c.tools_ok = any(t["name"] == "check_all_records" or (t["name"] == "check_inspection_record"
                     and str(t["args"].get("inspection_id", "")).upper() == row["case_id"].upper())
                     for t in result.tool_trace)
    c.ids_preserved = ids_preserved(result.answer_markdown, truth, result.grounded_ids, result.grounded_global_ids,
                                    registry)
    c.guardrail_pass = result.guardrail.passed and not result.error
    return c


def evaluate(records_paths: dict[str, Path], answer_key_path: str | Path, registry: dict[str, Location],
             checklist: Checklist, ctx: dict | None = None, mode: str = "pipeline", provider: str = "offline",
             repeats: int = 1, client: Any = None, sets: Iterable[str] | None = None) -> EvaluationResult:
    """Evaluate one or more record sets (``{"core": path, ...}``) against the answer key.

    ``mode`` is "pipeline", "agent" or "both". Agent mode uses ``client`` (or
    ``make_client(provider)``) and repeats each case ``repeats`` times.
    """
    from .agent.tools import AgentSettings, ToolBox

    wanted = list(sets) if sets else list(records_paths)
    rows = [r for r in load_answer_key(answer_key_path) if r["set"] in wanted]
    modes = ["pipeline", "agent"] if mode == "both" else [mode]
    if "agent" in modes and client is None:
        from .agent.llm import make_client

        client = make_client(provider)
    cases: list[CaseResult] = []
    batches: list[dict[str, Any]] = []
    for set_name in wanted:
        records = load_records(records_paths[set_name])
        record_types = {r.inspection_id: r.issue_type for r in records}
        set_rows = [r for r in rows if r["set"] == set_name]
        for key in sorted({_batch_key(r) for r in set_rows}):
            as_of = parse_timestamp(key[0]) if key[0] else None
            max_age = float(key[1]) if key[1] else None
            batches.append({"set": set_name, "as_of": key[0], "max_age_hours": max_age,
                            "cases": sum(_batch_key(r) == key for r in set_rows)})
            run = run_inspection(records, registry, checklist, ctx=ctx, as_of=as_of, max_age_hours=max_age)
            for row in (r for r in set_rows if _batch_key(r) == key):
                itype = _issue_type(row, record_types, registry)
                if "pipeline" in modes:
                    f = run.finding(row["case_id"])
                    cases.append(score_case(row, f.to_dict() if f else None, itype, "pipeline"))
                if "agent" in modes:
                    settings = AgentSettings(as_of=as_of, max_age_hours=max_age, live_ifc=False)
                    factory = lambda: ToolBox(records, registry, checklist, ctx, settings)  # noqa: E731
                    truth = run.finding(row["case_id"])
                    for rep in range(1, max(1, repeats) + 1):
                        cases.append(_agent_case(row, factory, client, itype, rep, truth.to_dict() if truth else None,
                                                 registry))
    order = {r["case_id"]: i for i, r in enumerate(rows)}
    cases.sort(key=lambda c: (c.mode != "pipeline", order.get(c.case_id, 0), c.repeat))
    meta = metadata(records_paths, wanted, answer_key_path, mode, provider if "agent" in modes else "",
                    getattr(client, "model", "") if client else "", repeats, batches, checklist)
    return EvaluationResult(cases=cases, metrics=grouped_metrics(cases), metadata=meta)


def sha256_file(path: str | Path) -> str:
    p = Path(path)
    return hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else ""


def code_version(src_dir: Path = SRC_DIR) -> str:
    """sha256 over the relative paths and contents of src/**/*.py (sorted)."""
    h = hashlib.sha256()
    for p in sorted(src_dir.rglob("*.py")):
        h.update(p.relative_to(src_dir).as_posix().encode())
        h.update(p.read_bytes())
    return h.hexdigest()


def metadata(records_paths: dict[str, Path], sets: list[str], answer_key_path: str | Path, mode: str, provider: str,
             model: str, repeats: int, batches: list[dict], checklist: Checklist) -> dict[str, Any]:
    from .config import BIM_CONTEXT_JSON, REGISTRY_CSV

    inputs = {f"records_{s}": {"file": Path(records_paths[s]).name, "sha256": sha256_file(records_paths[s])}
              for s in sets}
    for label, path in (("answer_key", answer_key_path), ("registry", REGISTRY_CSV),
                        ("checklist", checklist.path), ("bim_context", BIM_CONTEXT_JSON)):
        inputs[label] = {"file": Path(path).name, "sha256": sha256_file(path)}
    return {"date": datetime.now().replace(microsecond=0).isoformat(), "bimsafe_version": __version__,
            "code_sha256": code_version(), "python": sys.version.split()[0], "platform": platform.platform(),
            "mode": mode, "provider": provider or "n/a", "model": model or "n/a", "repeats": repeats,
            "sets": sets, "batches": batches, "checklist_version": checklist.version, "inputs": inputs}


def results_rows(result: EvaluationResult) -> list[dict[str, Any]]:
    return [asdict(c) for c in result.cases]


def write_results_csv(result: EvaluationResult, path: Path) -> None:
    rows = results_rows(result)
    with open(path, "w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0]) if rows else ["case_id"], lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def write_outputs(result: EvaluationResult, out_dir: Path) -> Path:
    """Write results.csv, metrics.json and report.md into ``out_dir`` (created)."""
    from .evaluation_report import render_report

    out_dir.mkdir(parents=True, exist_ok=True)
    write_results_csv(result, out_dir / "results.csv")
    (out_dir / "metrics.json").write_text(json.dumps({"metadata": result.metadata, "metrics": result.metrics},
                                                     indent=2, sort_keys=True, ensure_ascii=False), encoding="utf-8")
    (out_dir / "report.md").write_text(render_report(result), encoding="utf-8")
    return out_dir
