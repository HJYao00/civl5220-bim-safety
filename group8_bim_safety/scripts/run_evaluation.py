"""Evaluate the pipeline and/or the agent against data/answer_key.csv.

    python scripts/run_evaluation.py --set all --mode both [--provider offline] [--repeats 1] [--write-docs]

API keys are read from the environment or the git-ignored .env in the project root
(DEEPSEEK_API_KEY / OPENAI_API_KEY / ANTHROPIC_API_KEY), never from the command line. DeepSeek:
``--provider deepseek`` (thinking mode off; ``--thinking`` turns it on). Writes outputs/evaluation/<YYYYmmdd-HHMMSS>/{results.csv,metrics.json,report.md};
--write-docs also regenerates docs/EVALUATION.md.
Exit codes: 0 ok · 1 a false Safe occurred · 2 the provider cannot be used (no key / SDK) ·
3 provider errors during agent cases.
"""
from __future__ import annotations

import argparse
import logging
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from bimsafe import bimctx, config  # noqa: E402
from bimsafe.agent.llm import client_ready, make_client  # noqa: E402
from bimsafe.checklist import load_checklist  # noqa: E402
from bimsafe.evaluation import evaluate, write_outputs  # noqa: E402
from bimsafe.evaluation_report import render_report  # noqa: E402
from bimsafe.registry import load_registry  # noqa: E402

SHOWN = (("n", "cases"), ("all_fields_count", "all 6 ok"), ("full_pass_rate", "full pass"),
         ("status_ok_rate", "status"), ("priority_ok_rate", "priority"), ("action_ok_rate", "action"),
         ("reason_ok_rate", "reason"),
         ("false_safe", "FALSE SAFE"), ("false_alarm", "false alarm"), ("verification_recall", "verif. recall"),
         ("tools_ok_rate", "tools"), ("ids_preserved_rate", "ids"), ("guardrail_pass_rate", "guardrail"))


def _fmt(v) -> str:
    if v is None:
        return "-"
    return f"{v:.0%}" if isinstance(v, float) else str(v)


def print_table(metrics: dict) -> None:
    groups = [("overall", metrics["overall"])] + [(f"set:{k}", v) for k, v in metrics["by_set"].items()] \
        + [(f"{k}", v) for k, v in metrics["by_issue_type"].items()] + [(f"mode:{k}", v) for k, v in metrics["by_mode"].items()]
    width = max(len(g) for g, _ in groups) + 2
    print("".ljust(width) + "".join(label.rjust(14) for _, label in SHOWN))
    for name, m in groups:
        print(name.ljust(width) + "".join(_fmt(m.get(k)).rjust(14) for k, _ in SHOWN))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Evaluate bimsafe against the answer key.")
    ap.add_argument("--set", choices=[*config.SAMPLE_SETS, "all"], default="all")
    ap.add_argument("--mode", choices=["pipeline", "agent", "both"], default="both")
    ap.add_argument("--provider", default="offline", help="offline | deepseek | openai | qwen | anthropic")
    ap.add_argument("--thinking", action="store_true", help="DeepSeek thinking mode (off by default)")
    ap.add_argument("--model", default=None)
    ap.add_argument("--base-url", default=None)
    ap.add_argument("--repeats", type=int, default=1, help="repeat each agent case k times (LLM providers)")
    ap.add_argument("--out", type=Path, default=config.OUTPUTS_DIR / "evaluation")
    ap.add_argument("--write-docs", action="store_true", help="also write docs/EVALUATION.md")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")

    client = None
    if args.mode != "pipeline":
        try:
            extra = {"thinking": True} if args.thinking and args.provider == "deepseek" else {}
            client = make_client(args.provider, model=args.model, base_url=args.base_url, **extra)
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        reason = client_ready(client)
        if reason:
            print(f"error: agent mode cannot run with provider '{args.provider}': {reason}. "
                  "Use --provider offline or --mode pipeline.", file=sys.stderr)
            return 2
    registry, checklist = load_registry(config.REGISTRY_CSV), load_checklist(config.CHECKLIST_JSON)
    ctx = bimctx.load_context()
    sets = list(config.SAMPLE_SETS) if args.set == "all" else [args.set]
    result = evaluate(config.SAMPLE_SETS, config.ANSWER_KEY_CSV, registry, checklist, ctx, mode=args.mode,
                      provider=args.provider, repeats=args.repeats, client=client, sets=sets)
    out_dir = write_outputs(result, args.out / datetime.now().strftime("%Y%m%d-%H%M%S"))
    print_table(result.metrics)
    print(f"\nwrote {out_dir.relative_to(ROOT) if out_dir.is_relative_to(ROOT) else out_dir}/"
          "{results.csv,metrics.json,report.md}")
    if args.write_docs:
        doc = config.DOCS_DIR / "EVALUATION.md"
        doc.write_text(render_report(result, title="Evaluation — Group 8 BIM safety-inspection agent", for_docs=True),
                       encoding="utf-8")
        print(f"wrote {doc.relative_to(ROOT)}")
    failed = [c.case_id for c in result.cases if not c.all_fields_ok]
    if failed:
        print(f"failed cases: {', '.join(sorted(set(failed)))}")
    errors = [c for c in result.cases if c.error and c.mode == "agent"]
    if result.metrics["overall"]["false_safe"]:
        return 1
    if errors:
        print(f"error: {len(errors)} agent case(s) failed with provider errors, e.g. {errors[0].error}", file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
