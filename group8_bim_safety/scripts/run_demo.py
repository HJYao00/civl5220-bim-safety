"""Demo: run the pipeline and the offline agent on a sample set and write every output.

    python scripts/run_demo.py [--set core|extended] [--out outputs/demo]

Writes findings.csv, inspection_run.json, inspection_report.pdf, plan_6F.png (if the BIM
context and plan module are available), issues.bcfzip (if the BCF module is available),
agent_answers.md and agent_trace.json.
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from bimsafe import bimctx, config  # noqa: E402
from bimsafe.agent import AgentSettings, ToolBox, make_client, run_agent  # noqa: E402
from bimsafe.checklist import load_checklist  # noqa: E402
from bimsafe.pipeline import run_inspection, run_to_json  # noqa: E402
from bimsafe.records import load_records, parse_timestamp  # noqa: E402
from bimsafe.registry import load_registry  # noqa: E402
from bimsafe.report.csv_export import findings_to_csv  # noqa: E402
from bimsafe.report.pdf import export_pdf  # noqa: E402

REQUESTS = ["Check all records and summarise the hazards", "Check T02", "What is at location R2?",
            "Which corridors are blocked?", "Show the BIM context of O1", "检查所有记录", "T05 怎么处理"]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--set", choices=sorted(config.SAMPLE_SETS), default="core")
    ap.add_argument("--out", type=Path, default=config.OUTPUTS_DIR / "demo")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    out: Path = args.out
    out.mkdir(parents=True, exist_ok=True)

    registry, checklist = load_registry(config.REGISTRY_CSV), load_checklist(config.CHECKLIST_JSON)
    ctx = bimctx.load_context()
    records = load_records(config.SAMPLE_SETS[args.set])
    as_of_text, max_age = config.SET_SETTINGS[args.set]
    as_of = parse_timestamp(as_of_text) if as_of_text else None
    run = run_inspection(records, registry, checklist, ctx=ctx, as_of=as_of, max_age_hours=max_age)
    written = [findings_to_csv(run.findings, out / "findings.csv") and out / "findings.csv"]
    (out / "inspection_run.json").write_text(run_to_json(run), encoding="utf-8")
    written.append(out / "inspection_run.json")
    written.append(export_pdf(run, ctx, checklist, out / "inspection_report.pdf", registry=registry,
                              data_source=config.SAMPLE_SETS[args.set].name, agent_provider="offline planner"))
    png = bimctx.plan_png(ctx, run.location_status)
    if png:
        (out / "plan_6F.png").write_bytes(png)
        written.append(out / "plan_6F.png")
    try:
        from bimsafe.report.bcf import export_bcf
        if ctx is not None:
            written.append(Path(export_bcf([f.to_dict() for f in run.findings], ctx, out / "issues.bcfzip")))
    except Exception as exc:  # module missing or not finished: the rest of the demo still works
        print(f"BCF export skipped: {type(exc).__name__}: {exc}")

    client = make_client("offline")
    answers, traces = [f"# Offline agent answers ({config.SAMPLE_SETS[args.set].name})\n"], []
    for request in REQUESTS:
        toolbox = ToolBox(records, registry, checklist, ctx, AgentSettings(as_of=as_of, max_age_hours=max_age,
                                                                           live_ifc=False))
        result = run_agent(request, toolbox, client)
        answers.append(f"## Request: {request}\n\n{result.answer_markdown}\n")
        traces.append({"request": request, "steps": result.steps, "guardrail": result.guardrail.to_dict(),
                       "tool_trace": result.tool_trace})
    (out / "agent_answers.md").write_text("\n".join(answers), encoding="utf-8")
    (out / "agent_trace.json").write_text(json.dumps(traces, indent=2, ensure_ascii=False), encoding="utf-8")
    written += [out / "agent_answers.md", out / "agent_trace.json"]

    s = run.summary
    print(f"{args.set}: {s['total']} records -> " + ", ".join(f"{v} {k}" for k, v in s["by_status"].items()))
    print("location status: " + ", ".join(f"{k}={v}" for k, v in run.location_status.items()))
    print(f"BIM context: {'loaded' if ctx else 'not available'}")
    for p in written:
        print(f"  wrote {Path(p).relative_to(ROOT) if Path(p).is_relative_to(ROOT) else p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
