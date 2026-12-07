"""Report figures that need pipeline or evaluation results (docs/figures/), matplotlib only, no network.

    python scripts/make_result_figures.py [--out docs/figures] [--only fig_plan_status fig_evaluation]
                                          [--eval-dir outputs/evaluation/<timestamp> | --eval-dir latest]

* ``fig_plan_status`` - the 6/F plan (``bimsafe.plan_view.render_plan``, ``layout="report"``) coloured by
  the CURRENT location status of the extended sample (as of 2026-11-21 18:00, max age 24 h, the
  answer-key settings of ``config.SET_SETTINGS``); each label also names the current record that
  decides the status.
* ``fig_evaluation`` - (a) expected vs returned status over the 63 answer-key cases with the
  false-Safe cells marked, the expected statuses per set; (b) accuracy per field for the pipeline
  and the offline agent.  By default the evaluation is recomputed with ``bimsafe.evaluation``
  (both modes, offline planner, < 1 s); ``--eval-dir`` reads a stored ``results.csv`` instead.

The style is the one of ``scripts/make_figures.py`` (imported, not copied): 170 mm width, PNG
300 dpi + SVG, DejaVu Sans, text >= 7 pt at print size, project status and priority colours.
Output is deterministic for a given environment (fixed SVG hash salt, no time stamps).
"""
from __future__ import annotations

import argparse
import contextlib
import csv
import importlib.util
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

import matplotlib  # noqa: E402
import matplotlib.colors  # noqa: E402
import matplotlib.text  # noqa: E402
from matplotlib.patches import Circle, Rectangle  # noqa: E402


def _load_style():
    """scripts/make_figures.py as a module: one source for fonts, colours, sizes and the Sheet helper."""
    spec = importlib.util.spec_from_file_location("make_figures", ROOT / "scripts" / "make_figures.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


mf = _load_style()
Sheet, STATUS, RC = mf.Sheet, mf.STATUS, mf.RC
INK, MUTED, LINE, EDGE, PANEL, WHITE = mf.INK, mf.MUTED, mf.LINE, mf.EDGE, mf.PANEL, mf.WHITE
FS, FS_SMALL, FS_HEAD, DPI, WIDTH_MM = mf.FS, mf.FS_SMALL, mf.FS_HEAD, mf.DPI, mf.WIDTH_MM
text_width_mm, wrap, line_h, text_on = mf.text_width_mm, mf.wrap, mf.line_h, mf.text_on

from bimsafe import bimctx, config  # noqa: E402
from bimsafe.checklist import load_checklist  # noqa: E402
from bimsafe.models import STATUS_HAZARD, STATUS_SAFE, STATUS_VERIFY, SUPERSEDING_REASONS  # noqa: E402
from bimsafe.pipeline import InspectionRun, run_inspection  # noqa: E402
from bimsafe.records import load_records, parse_timestamp  # noqa: E402
from bimsafe.registry import load_registry  # noqa: E402

DEFAULT_OUT = ROOT / "docs" / "figures"
EVAL_ROOT = config.OUTPUTS_DIR / "evaluation"
PLAN_SET = "extended"
STATUS_ORDER = (STATUS_HAZARD, STATUS_VERIFY, STATUS_SAFE)   # most severe first
SEVERITY = {STATUS_HAZARD: 2, STATUS_VERIFY: 1, STATUS_SAFE: 0}
FIELDS = (("location", "location_ok"), ("status", "status_ok"), ("checklist", "checklist_ok"),
          ("action", "action_ok"), ("reason", "reason_ok"), ("priority", "priority_ok"),
          ("full pass", "full_pass"), ("all six fields", "all_fields_ok"))
SET_LABELS = {"core": "core (T01–T06)", "extended": "extended (E01–E30)",
              "adversarial": "adversarial (A01–A27)"}


def save(fig, outdir: Path, name: str) -> List[Path]:
    """PNG (300 dpi) + SVG exactly as make_figures.Sheet.save writes them."""
    outdir.mkdir(parents=True, exist_ok=True)
    png, svg = outdir / f"{name}.png", outdir / f"{name}.svg"
    fig.savefig(png, dpi=DPI, facecolor="white", metadata={"Software": None})
    fig.savefig(svg, facecolor="white", metadata={"Date": None, "Creator": None})
    return [png, svg]


# ----------------------------------------------------------------------------- figure 8: plan by current status
def plan_run(set_name: str = PLAN_SET) -> Tuple[InspectionRun, dict, str, Optional[float]]:
    """Pipeline run of a sample set with its answer-key report settings; returns (run, ctx, as_of, max_age)."""
    registry, checklist = load_registry(config.REGISTRY_CSV), load_checklist(config.CHECKLIST_JSON)
    ctx = bimctx.load_context()
    as_of_text, max_age = config.SET_SETTINGS[set_name]
    as_of = parse_timestamp(as_of_text) if as_of_text else None
    run = run_inspection(load_records(config.SAMPLE_SETS[set_name]), registry, checklist, ctx=ctx, as_of=as_of,
                         max_age_hours=max_age)
    return run, ctx, as_of_text, max_age


def current_by_location(run: InspectionRun) -> Dict[str, dict]:
    """{location_id: {"status", "deciding": Finding, "others": [Finding]}} from the current findings.

    The deciding record is the current finding with the worst status (the location status is the
    worst current finding); among equals the latest record that takes part in supersession.
    """
    out: Dict[str, dict] = {}
    for loc_id, status in run.location_status.items():
        cur = [f for f in run.findings if f.location_matched and f.location_id == loc_id and f.is_current]
        if not cur:
            out[loc_id] = {"status": status, "deciding": None, "others": []}
            continue
        best = max(cur, key=lambda f: (SEVERITY.get(f.status, 0), f.reason_code in SUPERSEDING_REASONS,
                                       f.timestamp or ""))
        out[loc_id] = {"status": status, "deciding": best, "others": [f for f in cur if f is not best]}
    return out


@contextlib.contextmanager
def _report_style_at_least(min_pt: float, deciding: Dict[str, str]) -> Iterator[None]:
    """Temporarily raise every report-layout font size of plan_view to ``min_pt`` and add the deciding
    record to each status label ("O2  HAZARD · E22"), so the plan's own label placement (collision
    avoidance, room names hidden under labels) runs on the final text.  Nothing is changed on disk."""
    from bimsafe import plan_view as pv

    old_style, old_label = pv._STYLE, getattr(pv, "_label_text", None)
    pv._STYLE = {k: dict(v) for k, v in old_style.items()}
    pv._STYLE["report"] = {k: max(v, min_pt) for k, v in old_style["report"].items()}
    if old_label is not None:
        def label(it, show_status, with_room=False):
            txt = old_label(it, show_status, with_room)
            rid = deciding.get(it.get("id", ""))
            if not rid or not show_status:
                return txt
            first, *rest = txt.split("\n")
            return "\n".join([f"{first} · {rid}"] + rest)
        pv._label_text = label
    try:
        yield
    finally:
        pv._STYLE = old_style
        if old_label is not None:
            pv._label_text = old_label


def fig_plan_status(out: Path) -> List[Path]:
    from bimsafe import plan_view as pv

    run, ctx, as_of_text, max_age = plan_run()
    if not ctx:
        raise _Skip("data/bim_context.json is not available")
    cur = current_by_location(run)
    deciding = {k: v["deciding"].inspection_id for k, v in cur.items() if v["deciding"] is not None}
    with _report_style_at_least(FS_SMALL, deciding):
        fig = pv.render_plan(ctx, run.location_status, layout="report")
    _hide_room_names_that_do_not_fit(fig, ctx)
    # the legend note explains the added record ID
    as_of = parse_timestamp(as_of_text) if as_of_text else None
    when = f" (as of {as_of.day} {as_of:%b %Y %H:%M})" if as_of else ""
    note = f"{pv.LEGEND_NOTE}. Label: location, status, current record{when}"
    if text_width_mm(note, FS_SMALL) > WIDTH_MM - 4.0:
        note = f"{pv.LEGEND_NOTE}. Label: location, status, current record"
    for t in fig.texts:
        if t.get_text() == pv.LEGEND_NOTE:
            t.set_text(note)
    for t in fig.findobj(matplotlib.text.Text):  # safety net: nothing below 7 pt at print size
        if t.get_fontsize() < FS_SMALL:
            t.set_fontsize(FS_SMALL)
    return save(fig, out, "fig_plan_status")


def _hide_room_names_that_do_not_fit(fig, ctx: dict, pad_mm: float = 0.4) -> int:
    """Room names (detail panels) at 7 pt are larger than plan_view's 5.2 pt: keep a name only if its
    text box lies inside its own room polygon, so no name sits on a wall or a neighbouring room."""
    from matplotlib.path import Path as MPath

    rooms: Dict[str, List[MPath]] = {}
    for sp in ctx.get("plan", {}).get("spaces", []):
        txt, nm = (sp.get("long_name") or "").strip(), (sp.get("name") or "").strip()
        label = f"{txt}\n{nm}" if txt and nm and nm not in txt else (txt or nm)
        if len(sp.get("polygon") or []) >= 3:
            rooms.setdefault(label, []).append(MPath(sp["polygon"]))
    renderer = fig.canvas.get_renderer()
    hidden = 0
    for ax in fig.axes:
        inv = ax.transData.inverted()
        pad_px = pad_mm / 25.4 * fig.dpi
        for t in ax.texts:
            paths = rooms.get(t.get_text())
            if not paths or not t.get_visible():
                continue
            bb = t.get_window_extent(renderer).expanded(1.0, 1.0)
            corners = inv.transform([(bb.x0 - pad_px, bb.y0 - pad_px), (bb.x1 + pad_px, bb.y0 - pad_px),
                                     (bb.x1 + pad_px, bb.y1 + pad_px), (bb.x0 - pad_px, bb.y1 + pad_px)])
            if not any(p.contains_points(corners).all() for p in paths):
                t.set_visible(False)
                hidden += 1
    return hidden


def plan_status_summary() -> List[dict]:
    """Rows for the caption: location, status, deciding record (time, condition, priority) and other current records."""
    run, _, _, _ = plan_run()
    rows = []
    for loc_id, v in current_by_location(run).items():
        d = v["deciding"]
        rows.append({"location": loc_id, "status": v["status"],
                     "record": d.inspection_id if d else "", "time": d.timestamp if d else "",
                     "condition": d.observed_condition if d else "", "reason": d.reason_code if d else "",
                     "priority": d.priority if d else "",
                     "others": [(f.inspection_id, f.reason_code, f.priority) for f in v["others"]]})
    rows.append({"location": "(not on plan)", "status": "",
                 "records": [(f.inspection_id, f.reason_code, f.priority) for f in run.findings
                             if f.is_current and not f.location_matched]})
    return rows


# ----------------------------------------------------------------------------- figure 9: evaluation
def latest_eval_dir(root: Path = EVAL_ROOT) -> Optional[Path]:
    dirs = sorted(p for p in root.glob("*") if (p / "results.csv").is_file()) if root.is_dir() else []
    return dirs[-1] if dirs else None


def _truthy(v) -> Optional[bool]:
    if isinstance(v, bool) or v is None:
        return v
    s = str(v).strip()
    return None if s == "" else s == "True"


def evaluation_rows(eval_dir: Optional[Path] = None) -> List[dict]:
    """Case rows (one per case and mode) from a stored results.csv, or recomputed (pipeline + offline agent)."""
    keys = ["case_id", "set", "mode", "expected_status", "got_status"] + [k for _, k in FIELDS] + \
        ["false_safe", "false_alarm", "tools_ok", "ids_preserved", "guardrail_pass"]
    if eval_dir is not None:
        with open(eval_dir / "results.csv", encoding="utf-8-sig", newline="") as fh:
            rows = list(csv.DictReader(fh))
        return [{k: (_truthy(r.get(k)) if k not in keys[:5] else r[k]) for k in keys} for r in rows
                if r.get("repeat", "0") in ("0", "1")]
    from bimsafe.evaluation import evaluate, results_rows

    registry, checklist = load_registry(config.REGISTRY_CSV), load_checklist(config.CHECKLIST_JSON)
    res = evaluate(config.SAMPLE_SETS, config.ANSWER_KEY_CSV, registry, checklist, bimctx.load_context(),
                   mode="both", provider="offline")
    return [{k: r[k] for k in keys} for r in results_rows(res)]


def evaluation_summary(rows: List[dict]) -> dict:
    """Numbers drawn in fig_evaluation (also used by the tests and the caption)."""
    by_mode = {m: [r for r in rows if r["mode"] == m] for m in ("pipeline", "agent")}
    s: dict = {"modes": {}}
    for m, rs in by_mode.items():
        if not rs:
            continue
        s["modes"][m] = {
            "n": len(rs),
            "matrix": {(e, g): sum(r["expected_status"] == e and r["got_status"] == g for r in rs)
                       for e in STATUS_ORDER for g in STATUS_ORDER},
            "fields": {k: sum(bool(r[k]) for r in rs) for _, k in FIELDS},
            "false_safe": sum(bool(r["false_safe"]) for r in rs),
            "false_alarm": sum(bool(r["false_alarm"]) for r in rs),
            "agent": {k: sum(bool(r[k]) for r in rs) for k in ("tools_ok", "ids_preserved", "guardrail_pass")
                      if any(r[k] is not None for r in rs)},
        }
    base = by_mode["pipeline"] or by_mode["agent"]
    order = [k for k in ("core", "extended", "adversarial") if any(r["set"] == k for r in base)]
    order += sorted({r["set"] for r in base} - set(order))
    s["sets"] = []
    for name in order:
        rs = [r for r in base if r["set"] == name]
        cnt = Counter(r["expected_status"] for r in rs)
        s["sets"].append({"set": name, "n": len(rs), **{st: cnt.get(st, 0) for st in STATUS_ORDER},
                          "correct": {m: sum(bool(r["all_fields_ok"]) for r in by_mode[m] if r["set"] == name)
                                      for m in s["modes"]}})
    s["n"] = len(base)
    return s


def _tint(hex_colour: str, a: float) -> Tuple[float, float, float]:
    r, g, b = matplotlib.colors.to_rgb(hex_colour)
    return (1 - a + a * r, 1 - a + a * g, 1 - a + a * b)


def fig_evaluation(out: Path, eval_dir: Optional[Path] = None) -> List[Path]:
    ev = evaluation_summary(evaluation_rows(eval_dir))
    modes = ev["modes"]
    pipe = modes.get("pipeline") or next(iter(modes.values()))
    n = ev["n"]
    W = WIDTH_MM

    # ---- layout constants (mm)
    x0, x_split = 2.0, 90.0
    y_hero, h_hero = 1.5, 17.0
    y_sec = y_hero + h_hero + 5.0
    # matrix
    w_rowh, w_cell, w_tot = 25.0, 15.5, 9.0
    h_colh, h_cell = 9.5, 10.5
    y_mat = y_sec + line_h(FS_HEAD) + line_h(FS_SMALL) * 2 + 3.2
    y_set = y_mat + h_colh + 3 * h_cell + 6.5
    set_rows = ev["sets"] + [{"set": "all", "n": n, **{st: sum(r[st] for r in ev["sets"]) for st in STATUS_ORDER},
                              "correct": {m: v["fields"]["all_fields_ok"] for m, v in modes.items()}}]
    h_row = 4.4
    y_end = y_set + line_h(FS) + 1.0 + h_row * len(set_rows) + 0.6 + 2 * line_h(FS_SMALL) + 0.5
    s = Sheet(y_end + 1.5)

    # ---- hero row: the message first
    agent = modes.get("agent")
    all_ok = [v["fields"]["all_fields_ok"] for v in modes.values()]
    who = "pipeline and offline agent" if len(modes) == 2 else ("pipeline" if "pipeline" in modes else "offline agent")
    hero_1 = f"{all_ok[0]}/{n}" if len(set(all_ok)) == 1 else " · ".join(f"{v}/{n}" for v in all_ok)
    fs_tot = sum(v["false_safe"] for v in modes.values())
    fa_tot = sum(v["false_alarm"] for v in modes.values())
    tiles = [
        (hero_1, f"cases correct on all six fields – {who}", None),
        (str(fs_tot), "false Safe: no Hazard or Verification Required case was returned as Safe",
         STATUS[STATUS_SAFE] if fs_tot == 0 else STATUS[STATUS_HAZARD]),
        (str(fa_tot), "false alarms: no Safe case was returned as Hazard", None),
    ]
    gap_t = 3.0
    w_t = (W - 2 * x0 - gap_t * (len(tiles) - 1)) / len(tiles)
    for i, (big, small, accent) in enumerate(tiles):
        x = x0 + i * (w_t + gap_t)
        s.rect(x, y_hero, w_t, h_hero, fc=PANEL, ec=accent or EDGE, lw=1.1 if accent else 0.6, r=1.4)
        if accent:
            s.rect(x, y_hero, 2.2, h_hero, fc=accent, ec=accent, lw=0, r=0.6, zorder=2)
        big_w = text_width_mm(big, 16, "bold")
        s.text(x + 5.0, y_hero + h_hero / 2, big, size=16, weight="bold", va="center_baseline")
        s.text(x + 5.0 + big_w + 3.0, y_hero + h_hero / 2, small, size=FS_SMALL, color=INK, va="center",
               wrap_mm=w_t - big_w - 10.0)

    # ---- (a) confusion matrix
    s.text(x0, y_sec, f"(a) Expected vs returned status, {n} cases", size=FS_HEAD, weight="bold")
    same = agent is None or "pipeline" not in modes or agent["matrix"] == pipe["matrix"]
    sub = ("Pipeline; the offline agent returns the identical matrix" if same and len(modes) == 2 else
           "Pipeline" if "pipeline" in modes else "Offline agent")
    s.text(x0, y_sec + line_h(FS_HEAD) + 0.3, sub + ". Rows: answer key; columns: returned by the rules.",
           size=FS_SMALL, color=MUTED, wrap_mm=x_split - x0 - 4.0)
    xm = x0 + w_rowh
    xs = [xm + j * w_cell for j in range(3)]
    short = {STATUS_HAZARD: "Hazard", STATUS_VERIFY: "Verification\nRequired", STATUS_SAFE: "Safe"}
    y_bar = y_mat + h_colh - 1.6          # status-coloured bar on top of each column
    s.text(x0, y_bar - 0.8, "returned \u2192\nexpected \u2193", size=FS_SMALL, color=MUTED, va="bottom")
    for j, st in enumerate(STATUS_ORDER):
        s.ax.add_patch(Rectangle((xs[j] + 0.4, y_bar), w_cell - 0.8, 1.1, fc=STATUS[st], ec="none", zorder=3))
        s.text(xs[j] + w_cell / 2, y_bar - 0.8, short[st], size=FS_SMALL, ha="center", va="bottom", weight="bold")
    s.text(xs[2] + w_cell + w_tot / 2, y_bar - 0.8, "total", size=FS_SMALL, color=MUTED, ha="center", va="bottom")
    m = pipe["matrix"]
    for i, e in enumerate(STATUS_ORDER):
        y = y_mat + h_colh + i * h_cell
        s.ax.add_patch(Rectangle((xm - 1.5, y + 0.4), 1.1, h_cell - 0.8, fc=STATUS[e], ec="none", zorder=3))
        s.text(x0, y + h_cell / 2, short[e], size=FS_SMALL, weight="bold", va="center")
        for j, g in enumerate(STATUS_ORDER):
            c = m[(e, g)]
            x = xs[j]
            false_safe = g == STATUS_SAFE and e != STATUS_SAFE
            false_alarm = e == STATUS_SAFE and g == STATUS_HAZARD
            if e == g:
                s.ax.add_patch(Rectangle((x + 0.4, y + 0.4), w_cell - 0.8, h_cell - 0.8, fc=_tint(STATUS[e], 0.28),
                                         ec=STATUS[e], lw=0.9, zorder=2))
                s.text(x + w_cell / 2, y + h_cell / 2, str(c), size=11, weight="bold", ha="center",
                       va="center_baseline")
            elif false_safe:
                s.ax.add_patch(Rectangle((x + 0.4, y + 0.4), w_cell - 0.8, h_cell - 0.8, fc=WHITE,
                                         ec=STATUS[STATUS_HAZARD], lw=1.3, zorder=3))
                s.text(x + w_cell / 2, y + h_cell / 2 - 0.9, str(c), size=11, weight="bold", ha="center",
                       va="center_baseline", color=STATUS[STATUS_HAZARD] if c else INK)
                s.text(x + w_cell / 2, y + h_cell - 1.2, "false Safe", size=FS_SMALL, ha="center", va="bottom",
                       color=STATUS[STATUS_HAZARD], weight="bold")
            else:
                s.ax.add_patch(Rectangle((x + 0.4, y + 0.4), w_cell - 0.8, h_cell - 0.8, fc=WHITE, ec=EDGE, lw=0.5,
                                         zorder=2))
                s.text(x + w_cell / 2, y + h_cell / 2 - (0.9 if false_alarm else 0), str(c), size=9,
                       ha="center", va="center_baseline", color=INK if c else MUTED)
                if false_alarm:
                    s.text(x + w_cell / 2, y + h_cell - 1.2, "false alarm", size=FS_SMALL, ha="center", va="bottom",
                           color=MUTED)
        s.text(xs[2] + w_cell + w_tot / 2, y + h_cell / 2, str(sum(m[(e, g)] for g in STATUS_ORDER)), size=FS,
               ha="center", va="center_baseline", color=MUTED)

    # per-set table: expected statuses per answer-key set and cases correct on all six fields
    cols = [("set", 31.0, "left"), ("cases", 10.0, "right"), (STATUS_HAZARD, 12.0, "right"),
            (STATUS_VERIFY, 11.0, "right"), (STATUS_SAFE, 9.0, "right"), ("correct", 13.0, "right")]
    cx = [x0]
    for _, w, _ in cols[:-1]:
        cx.append(cx[-1] + w)
    x_tab1 = cx[-1] + cols[-1][1]
    heads = {"set": "answer-key set", "cases": "cases", STATUS_HAZARD: "Hazard", STATUS_VERIFY: "Verif.",
             STATUS_SAFE: "Safe", "correct": "correct"}
    yy = y_set
    for (k, w, ha), x in zip(cols, cx):
        s.text(x + (w if ha == "right" else 0.0), yy, heads[k], size=FS_SMALL, color=MUTED, ha=ha, weight="bold")
    yy += line_h(FS) + 1.0
    s.ax.plot([x0, x_tab1], [yy - 0.6, yy - 0.6], color=EDGE, lw=0.6)
    for r in set_rows:
        total = r["set"] == "all"
        if total:
            s.ax.plot([x0, x_tab1], [yy - 0.3, yy - 0.3], color=LINE, lw=0.6)
        corr = r["correct"]
        corr_txt = f"{next(iter(corr.values()))}/{r['n']}" if len(set(corr.values())) <= 1 else \
            " \u00b7 ".join(f"{v}/{r['n']}" for v in corr.values())
        vals = {"set": "all sets" if total else SET_LABELS.get(r["set"], r["set"]), "cases": str(r["n"]),
                STATUS_HAZARD: str(r[STATUS_HAZARD]), STATUS_VERIFY: str(r[STATUS_VERIFY]),
                STATUS_SAFE: str(r[STATUS_SAFE]), "correct": corr_txt}
        for (k, w, ha), x in zip(cols, cx):
            s.text(x + (w if ha == "right" else 0.0), yy + 0.2, vals[k], size=FS_SMALL, ha=ha,
                   weight="bold" if total else "normal")
        yy += h_row
    s.text(x0, yy + 0.6, "Hazard / Verif. / Safe: expected status in the answer key. Correct: all six fields "
           "(pipeline and offline agent alike).", size=FS_SMALL, color=MUTED, wrap_mm=x_tab1 - x0)

    # ---- (b) accuracy per field
    xb = x_split + 2.0
    s.ax.plot([x_split - 1.0, x_split - 1.0], [y_sec, y_end], color=EDGE, lw=0.5)
    s.text(xb, y_sec, "(b) Accuracy per field", size=FS_HEAD, weight="bold")
    s.text(xb, y_sec + line_h(FS_HEAD) + 0.3, f"share of the {n} answer-key cases scored correct (%)",
           size=FS_SMALL, color=MUTED)
    x_lab, x_t0, x_t1 = xb, xb + 21.0, xb + 47.0
    x_v = [x_t1 + 8.5, x_t1 + 19.5]
    order = [mm for mm in ("pipeline", "agent") if mm in modes]
    names = {"pipeline": "pipeline", "agent": "offline agent"}
    style = {"pipeline": dict(fc=INK, ec=WHITE, lw=0.6), "agent": dict(fc=WHITE, ec=INK, lw=0.9)}
    off = {"pipeline": -0.95, "agent": 0.95} if len(order) == 2 else {order[0]: 0.0}
    y_leg = y_mat - 0.2
    xl = x_lab
    for mm in order:  # legend: marker shape + name (identity never by colour alone)
        s.ax.add_patch(Circle((xl + 1.0, y_leg), 0.95, zorder=4, **style[mm]))
        s.text(xl + 3.0, y_leg, names[mm], size=FS_SMALL, va="center_baseline")
        xl += 6.0 + text_width_mm(names[mm], FS_SMALL)
    for j, mm in enumerate(order):
        s.text(x_v[j] if len(order) == 2 else x_v[1], y_leg, "pipeline" if mm == "pipeline" else "agent",
               size=FS_SMALL, color=MUTED, ha="center", va="center_baseline", weight="bold")
    y_r0 = y_mat + 3.5
    h_r = 5.6
    n_rows = len(FIELDS)
    y_axis = y_r0 + n_rows * h_r + 0.6
    for pct in (0, 25, 50, 75, 100):  # recessive grid
        x = x_t0 + (x_t1 - x_t0) * pct / 100
        s.ax.plot([x, x], [y_r0 - 1.0, y_axis], color=EDGE if pct < 100 else LINE, lw=0.4 if pct < 100 else 0.6,
                  zorder=1)
        s.text(x, y_axis + 0.6, str(pct), size=FS_SMALL, color=MUTED, ha="center")
    for i, (label, key) in enumerate(FIELDS):
        y = y_r0 + i * h_r + h_r / 2
        summary_row = key in ("full_pass", "all_fields_ok")
        if key == "full_pass":
            s.ax.plot([x_lab, W - 2.0], [y - h_r / 2, y - h_r / 2], color=LINE, lw=0.5, zorder=1)
        s.text(x_lab, y, label, size=FS if summary_row else FS_SMALL, weight="bold" if summary_row else "normal",
               va="center_baseline")
        s.ax.plot([x_t0, x_t1], [y, y], color=PANEL, lw=2.2, solid_capstyle="round", zorder=1)
        for j, mm in enumerate(order):
            k = modes[mm]["fields"][key]
            nn = modes[mm]["n"]
            s.ax.add_patch(Circle((x_t0 + (x_t1 - x_t0) * k / nn, y + off[mm]), 0.95, zorder=4 + j, **style[mm]))
            s.text(x_v[j] if len(order) == 2 else x_v[1], y, f"{k}/{nn}", size=FS_SMALL, ha="center",
                   va="center_baseline", weight="bold" if summary_row else "normal")
    notes = ["Full pass = location, status, action and priority correct; all six fields adds checklist item "
             "and reason code."]
    if agent and agent["agent"]:
        a = agent["agent"]
        notes.append(f"Offline agent also: check tool called {a.get('tools_ok', 0)}/{agent['n']}, IDs and statuses "
                     f"preserved in the answer {a.get('ids_preserved', 0)}/{agent['n']}, guardrail passed "
                     f"{a.get('guardrail_pass', 0)}/{agent['n']}.")
    yy = y_axis + line_h(FS_SMALL) + 1.6
    for t in notes:
        _, hh = s.text(xb, yy, t, size=FS_SMALL, color=MUTED, wrap_mm=W - xb - 2.0)
        yy += hh + 0.6
    if yy > s.h - 1.0:
        raise RuntimeError(f"fig_evaluation: notes overflow ({yy:.1f} > {s.h:.1f} mm)")
    return s.save(out, "fig_evaluation")


FIGURES = {"fig_plan_status": fig_plan_status, "fig_evaluation": fig_evaluation}


def main(argv: Optional[Sequence[str]] = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--out", default=str(DEFAULT_OUT))
    p.add_argument("--only", nargs="*", help="figure names to build (default: all)")
    p.add_argument("--eval-dir", default=None,
                   help="read results.csv from this outputs/evaluation/<timestamp> folder ('latest' = newest) "
                        "instead of recomputing the evaluation")
    a = p.parse_args(argv)
    out = Path(a.out)
    names = a.only or list(FIGURES)
    unknown = [n for n in names if n not in FIGURES]
    if unknown:
        print(f"unknown figure(s): {unknown}; available: {list(FIGURES)}")
        return 2
    eval_dir = None
    if a.eval_dir:
        eval_dir = latest_eval_dir() if a.eval_dir == "latest" else Path(a.eval_dir)
        if eval_dir is None or not (eval_dir / "results.csv").is_file():
            print(f"no results.csv in {a.eval_dir}")
            return 2
    written = []
    with matplotlib.rc_context(RC):
        for n in names:
            t0 = time.perf_counter()
            try:
                files = fig_evaluation(out, eval_dir) if n == "fig_evaluation" else FIGURES[n](out)
            except _Skip as exc:
                print(f"skip {n}: {exc}")
                continue
            written += files
            print(f"{n}: {', '.join(f.name for f in files)} ({time.perf_counter() - t0:.1f} s)")
    print(f"{len(written)} files written to {out}")
    return 0


class _Skip(Exception):
    """A figure needs data that is not available (e.g. the cached BIM context)."""


if __name__ == "__main__":
    raise SystemExit(main())
