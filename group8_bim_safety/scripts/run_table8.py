"""Evaluate the course agent using the code2video AI Hub Responses route."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
import hashlib
import json
import re
from pathlib import Path
import sys
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from bimsafe import bimctx, config
from bimsafe.agent.agent import run_agent
from bimsafe.agent.llm import LLMResponse, ToolCall
from bimsafe.agent.tools import AgentSettings, ToolBox
from bimsafe.checklist import load_checklist
from bimsafe.evaluation import ids_preserved, load_answer_key, score_case
from bimsafe.pipeline import run_inspection
from bimsafe.records import load_records, parse_timestamp
from bimsafe.registry import load_registry


class ResponsesClient:
    provider = "deepseek"

    def __init__(self, hub, spec, auth):
        self.model = spec["model"]
        self.endpoint = hub.ENDPOINTS["responses"]
        self.auth = auth
        workspace = Path(hub.ROOT).parent
        self.private_paths = {str(ROOT), str(hub.ROOT), str(workspace)}
        if workspace.name:
            self.private_paths.add(workspace.name)
        if len(workspace.parts) > 1:
            self.private_paths.add("/" + workspace.parts[1] + "/")
        self.private_paths.discard("/")
        self.history = []
        self.usage = []

    def complete(self, system, messages, tools):
        if not self.history:
            self.history.append({"role": "user", "content": messages[0].content})
        else:
            tool_messages = []
            for m in reversed(messages):
                if m.role != "tool":
                    break
                tool_messages.append({"type": "function_call_output", "call_id": m.tool_call_id, "output": m.content})
            self.history.extend(reversed(tool_messages))
        body = dict(model=self.model, input=[{"role": "system", "content": system}, *self.history],
                    tools=[dict(type="function", **t) for t in tools], stream=False,
                    max_output_tokens=4096, reasoning={"effort": "low"})
        wire = json.dumps(body, ensure_ascii=False)
        private = (*self.private_paths, "/root/", "/home/", "/Users/",
                   "/private/", "/tmp/", "/data/", "/mnt/", "file://")
        if any(marker.lower() in wire.lower() for marker in private) or re.search(r"[A-Za-z]:\\\\", wire):
            raise ValueError("Local path detected in outbound request")
        req = Request(self.endpoint, wire.encode(), {"Authorization": self.auth, "Content-Type": "application/json"})
        try:
            with urlopen(req, timeout=120) as response:
                data = json.load(response)
        except HTTPError as exc:
            raise RuntimeError(f"AI Hub HTTP {exc.code}") from None
        if data.get("error") or data.get("status") == "failed":
            raise RuntimeError("AI Hub response failed")
        self.usage.append(data.get("usage"))
        output = data["output"]
        self.history.extend(output)
        calls = [ToolCall(i["call_id"], i["name"], json.loads(i["arguments"])) for i in output if i["type"] == "function_call"]
        content = "\n".join(p["text"] for i in output if i["type"] == "message" for p in i["content"] if p["type"] == "output_text")
        return LLMResponse(content, calls, "length" if data.get("status") == "incomplete" else "stop")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("phase", choices=["probe", "smoke", "full"])
    ap.add_argument("--hub", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    sys.path.insert(0, str(args.hub.resolve()))
    import aihub
    spec = aihub.model_spec("deepseek-v4.1-flash")
    key = aihub._key()
    cache_id = hashlib.md5((spec["seed"] + ":" + key).encode()).hexdigest()
    auth = f"Bearer {key}?provider={spec['providers'][0]}&cache_task_id={cache_id}"
    args.out.mkdir(parents=True, exist_ok=True)
    registry = load_registry(config.REGISTRY_CSV)
    checklist = load_checklist(config.CHECKLIST_JSON)
    ctx = bimctx.load_context()
    records = {s: load_records(p) for s, p in config.SAMPLE_SETS.items()}
    rows = load_answer_key(config.ANSWER_KEY_CSV)
    if args.phase != "full":
        rows = [row for row in rows if row["set"] == "core"]
    if args.phase == "probe":
        rows = rows[:1]

    def one(job):
        row, rep = job
        path = args.out / f"{row['case_id']}-{rep}.json"
        if path.exists():
            raise FileExistsError(path)
        batch = records[row["set"]]
        settings = AgentSettings(as_of=parse_timestamp(row["as_of"]) if row["as_of"] else None,
                                 max_age_hours=float(row["max_age_hours"]) if row["max_age_hours"] else None, live_ifc=False)
        box = ToolBox(batch, registry, checklist, ctx, settings)
        truth = run_inspection(batch, registry, checklist, ctx=ctx, as_of=settings.as_of, max_age_hours=settings.max_age_hours).finding(row["case_id"]).to_dict()
        client = ResponsesClient(aihub, spec, auth)
        result = run_agent("Check " + row["case_id"], box, client)
        got = next((f for f in result.findings if f["inspection_id"] == row["case_id"]), None)
        score = score_case(row, got, truth["issue_type"], "agent", rep)
        score.tools_ok = any(t["name"] == "check_all_records" or (t["name"] == "check_inspection_record" and
                             str(t["args"].get("inspection_id", "")).upper() == row["case_id"]) for t in result.tool_trace)
        score.ids_preserved = bool(got and got["priority"] == truth["priority"] and ids_preserved(result.answer_markdown, truth, result.grounded_ids, result.grounded_global_ids, registry))
        score.guardrail_pass = bool(result.llm_narrative and result.guardrail.passed and not result.error)
        payload = dict(score=asdict(score), result=result.to_dict(), usage=client.usage, cache_seed=spec["seed"])
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2))
        print(row["case_id"], rep, result.stop_reason, result.steps, result.error, flush=True)
        return not result.error and score.tools_ok and all(u and "total_tokens" in u for u in client.usage)

    jobs = [(row, rep) for rep in range(1, 4 if args.phase == "full" else 2) for row in rows]
    with ThreadPoolExecutor(max_workers=6) as pool:
        return 0 if all(list(pool.map(one, jobs))) else 1


if __name__ == "__main__":
    raise SystemExit(main())
