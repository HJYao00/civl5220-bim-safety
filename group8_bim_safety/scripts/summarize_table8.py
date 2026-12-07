"""Summarize three complete rounds, including failed attempts in rate denominators."""
import json
from functools import lru_cache
from collections import defaultdict
from pathlib import Path
from statistics import mean
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from bimsafe.agent.narrative import parse_table
from bimsafe import config, bimctx
from bimsafe.checklist import load_checklist
from bimsafe.config import ANSWER_KEY_CSV
from bimsafe.pipeline import run_inspection
from bimsafe.records import load_records, parse_timestamp
from bimsafe.registry import load_registry
from bimsafe.evaluation import load_answer_key


def summarize(folder):
    key = {row["case_id"]: row for row in load_answer_key(ANSWER_KEY_CSV)}
    checklist = load_checklist(config.CHECKLIST_JSON)
    registry = load_registry(config.REGISTRY_CSV)
    context = bimctx.load_context()

    @lru_cache(None)
    def reference(group, as_of, max_age):
        return run_inspection(load_records(config.SAMPLE_SETS[group]), registry, checklist, ctx=context,
                              as_of=parse_timestamp(as_of) if as_of else None,
                              max_age_hours=float(max_age) if max_age else None)

    cases = defaultdict(dict)
    counts = dict(row_match=0, check=0, preserved=0, kept=0, completed=0, structured_agreement=0, raw_exact_agreement=0)
    steps, tokens = [], []
    for path in sorted(folder.glob("*.json")):
        data = json.loads(path.read_text())
        score, result = data["score"], data["result"]
        case, rep = score["case_id"], score["repeat"]
        if rep in cases[case]:
            raise ValueError(f"Duplicate {case}/{rep}")
        completed = not result["error"] and result["stop_reason"] == "final"
        counts["completed"] += completed
        counts["check"] += score["tools_ok"]
        row = parse_table(result["answer_markdown"]).get(case)
        fields = ("Inspection", "Location", "GlobalId", "Status", "Priority")
        signature = tuple(row[k] for k in fields) if row else None
        k = key[case]
        truth = reference(k["set"], k["as_of"], k["max_age_hours"]).finding(case).to_dict()
        expected_row = tuple(truth.get(field) or "-" for field in
                             ("inspection_id", "location_id", "element_id", "status", "priority"))
        counts["row_match"] += bool(completed and signature == expected_row)
        counts["preserved"] += bool(completed and row and score["ids_preserved"] and row["Priority"] == score["got_priority"])
        counts["kept"] += score["guardrail_pass"]
        cases[case][rep] = (signature if completed else None, result["llm_narrative"] if completed else None)
        if completed:
            if len(data["usage"]) != result["steps"] or not all(u and "total_tokens" in u for u in data["usage"]):
                raise ValueError(f"Incomplete usage for {case}/{rep}")
            steps.append(result["steps"])
            tokens.append(sum(u["total_tokens"] for u in data["usage"]))
    expected = {r["case_id"] for r in load_answer_key(ANSWER_KEY_CSV)}
    if set(cases) != expected or any(set(r) != {1, 2, 3} for r in cases.values()):
        raise ValueError("Expected all 63 cases in each of three rounds")
    for rounds in cases.values():
        for index, metric in enumerate(("structured_agreement", "raw_exact_agreement")):
            answers = {r[index] for r in rounds.values()}
            counts[metric] += bool(len(answers) == 1 and next(iter(answers)))
    return dict(cases=len(cases), runs=3*len(cases), **counts, mean_steps=mean(steps),
                mean_tokens=mean(tokens), total_tokens=sum(tokens), mean_tokens_per_call=sum(tokens)/sum(steps))


if __name__ == "__main__":
    print(json.dumps(summarize(Path(sys.argv[1])), indent=2))
