# BIM-linked AI agent for construction-site safety inspection

**CIVL 5220 (BIM), HKUST — Group 8.** A prototype that checks supplied inspection records for
**uncovered floor openings** and **blocked access routes** on **6/F of the HKUST GGT IFC model**,
links every finding to the IFC element (GlobalId) through a BIM location registry, explains the
results with a tool-calling LLM agent (or an offline planner), and exports CSV, PDF, BCF 2.1 and
JSON reports for review by a competent person.

The safety status of a record is **never** decided by the LLM: deterministic rules decide it, and
missing, unclear, stale or contradictory information always leads to *Verification Required*.
Since rule revision v1.1 (SPEC §12, after an independent code review) **Safe requires an explicit,
un-negated, unqualified safe statement**.

---

## Quick start

Python **3.10 or newer**. The package needs no install step: the app, scripts and tests add `src/`
to the import path themselves.

**Windows (PowerShell)**

```powershell
py -3.10 -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
streamlit run app/streamlit_app.py
```

**Linux / macOS**

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
streamlit run app/streamlit_app.py
```

The app opens at <http://localhost:8501>. It works **without an API key** (offline planner) and
**without IfcOpenShell** (cached `data/bim_context.json`).

| Task | Command |
|---|---|
| Web app | `streamlit run app/streamlit_app.py` |
| Tests | `python -m pytest -q` |
| Demo (all outputs to `outputs/demo/`) | `python scripts/run_demo.py` |
| Evaluation (+ regenerate `docs/EVALUATION.md`) | `python scripts/run_evaluation.py --set all --mode both --write-docs` |
| LLM evaluation with DeepSeek, k repeats | `python scripts/run_evaluation.py --mode agent --provider deepseek --repeats 3` |
| Regenerate the regulatory matrix / interface docs | `python scripts/write_regulatory_matrix.py` · `python scripts/write_interfaces.py` |
| Rebuild BIM context from the IFC (needs ifcopenshell) | `python scripts/build_bim_context.py` |
| IDS check of the model (needs ifctester) | `python scripts/check_ids.py` |

---

## Architecture

```mermaid
flowchart LR
    subgraph DATA["data/"]
        IFC[("HKUST_GGTv3.ifc<br/>IFC2X3")]
        REG["bim_locations.csv<br/>location registry"]
        CTX["bim_context.json<br/>cached BIM context"]
        CL["checklist.json<br/>items, phrases, actions"]
        CSV["inspection CSV<br/>(core / extended / upload)"]
        KEY["answer_key.csv"]
    end
    IFC -- "ifc_to_registry.py" --> REG
    IFC -- "build_bim_context.py" --> CTX
    CSV --> REC["records.py<br/>aliases, encodings, timestamps"]
    REC --> RULES
    REG --> RULES
    CL --> NORM["normalize.py<br/>vocabulary, negation, partial"]
    NORM --> RULES["rules.py<br/>the only status decision"]
    CTX --> RULES
    RULES --> PIPE["pipeline.py<br/>supersession, summary"]
    PIPE --> TOOLS["agent/tools.py<br/>8 JSON tools"]
    TOOLS <--> LOOP["agent/agent.py<br/>tool loop, max_steps"]
    LOOP <--> LLM{{"DeepSeek · OpenAI-compatible ·<br/>Anthropic · offline planner"}}
    LOOP --> GUARD["guardrails.py<br/>whitelist per ID: exact label + priority"]
    PIPE --> OUT["CSV · PDF · BCF 2.1 · JSON"]
    PIPE --> APP["Streamlit app"]
    GUARD --> APP
    PIPE --> EVAL["evaluation.py"]
    KEY --> EVAL
```

The agent speaks one internal message / tool-call format. `OpenAICompatibleClient` translates it to
`chat.completions` (`tools=[{"type": "function", ...}]`, `role="tool"` messages with `tool_call_id`);
`AnthropicClient` translates it to the Messages API (`tools=[{name, description, input_schema}]`,
`tool_use` / `tool_result` blocks, top-level `system`). The offline planner emits the same tool calls
from keyword / regex rules (English and a few Chinese keywords), so the loop, findings table and
guardrail are identical with and without a key.

Every answer is **narrative + a findings table and a required-actions list built only from tool
results + a tool-call count**. The guardrail is a **whitelist per ID** (rule v1.3, SPEC §14.4): first,
verbatim quotes of the tools' own action / finding / requirement / response strings are removed (quoting
"keep the access route free of obstruction" is never a violation); then every sentence or list item that
names an inspection ID must contain that ID's exact status label (Safe / Hazard / Verification Required,
安全 / 隐患 or 危险 / 需核实 or 待核实) in its own clause group and no other label, and a stated priority or
rank must be the ID's own. Sentences naming only location IDs (or registry names such as "CORRIDOR-B", or
GlobalIds) are checked against the location's current status. In sentences without IDs, counts ("zero
hazards", "4 of 6 are safe", "两个隐患") must match and a benign claim (fine, under control, 没事 …) fails
unless everything in scope is Safe. Order claims (most urgent, #1, numbered lists, ">", "then", 先…再…)
must follow the ranks; IDs after "superseded by" are references. Paraphrases without a label ("T02 is
under control", "R2 可以通行", "T05 is #1") therefore fail by construction, and the narrative is replaced by
the deterministic summary. The system prompt tells the model to write the exact label and priority next to
every ID and to quote actions verbatim. No check tool called → no ID or condition may be mentioned. Replies
cut off by the token limit are never used.

## Design principles

1. **Deterministic safety decisions.** Status (Safe / Hazard / Verification Required) is decided
   only in `rules.py`; the LLM never sets or changes it.
2. **Fail-safe asymmetry.** Missing, ambiguous, stale, unmatched or contradictory information →
   *Verification Required*. **Safe requires an explicit, un-negated, unqualified safe statement**
   (rule v1.1): a negated safe phrase is a Hazard, a negated hazard word ("no pallets") or a hedged
   statement ("should be covered", "clear?", "reported clear") is Verification Required. An optional
   LLM interpretation of free text may escalate to Hazard (only with a verbatim evidence quote) but can
   never produce Safe. False-safe count must be 0.
3. **Traceability.** Each finding carries inspection ID → location ID → IFC GlobalId → BIM context →
   rule / reason → checklist item and sources → action. The app shows this chain per finding.
4. **BIM as the location reference.** Locations resolve through the IFC-derived registry; context
   (host slab, room, rooms served, fall height, nearest stair) comes from the model via a cached JSON.
5. **Graceful degradation.** No API key → offline planner; provider error → clear message and an
   offline fallback; no IfcOpenShell → cached JSON; no BIM context → reports without the plan.

## Decision rules (summary)

| Check (in order) | Status | Reason | Action |
|---|---|---|---|
| Location ID empty | Verification Required | `MISSING_LOCATION` | `confirm_location` |
| Location not in registry | Verification Required | `UNMATCHED_LOCATION` | `confirm_location` |
| Issue type ≠ registry type | Verification Required | `TYPE_MISMATCH` | `correct_record` |
| Timestamp unreadable | Verification Required | `INVALID_TIMESTAMP` | `correct_record` |
| Timestamp > as-of (or current time) + 5 min | Verification Required | `FUTURE_TIMESTAMP` | `correct_record` |
| Older than max age | Verification Required | `STALE_RECORD` | `re_inspect` |
| Partial protection / obstruction | Verification Required | `PARTIAL_CONDITION` | `verify_on_site` |
| Hazard and safe cues together | Verification Required | `CONFLICTING_CONDITION` | `verify_on_site` |
| Hazard condition (uncovered / blocked, incl. negated safe phrase) | **Hazard** | `OK` | `install_protection` / `clear_route` |
| Safe phrase with a doubt marker or stray negation | Verification Required | `UNCERTAIN_CONDITION` | `verify_on_site` |
| Explicit, unqualified safe condition (covered, guarded / clear) | **Safe** | `OK` | `none` |
| Only negated hazard words ("no pallets", "not open") | Verification Required | `UNCERTAIN_CONDITION` | `verify_on_site` |
| Nothing recognised / empty | Verification Required | `UNKNOWN_CONDITION` | `verify_on_site` |

Condition text is normalised with the checklist's phrase lists (rule v1.1): text is NFKC-normalised,
invisible characters are removed and split prefixes are joined ("un-covered" → "uncovered"); then
exact vocabulary → whole-string synonym → phrase scan (English on word boundaries, Chinese as
substrings, longest phrase first). An English negator within the three preceding words (no
punctuation in between) or a Chinese negator just before a Chinese phrase turns a safe phrase into the
hazard condition and drops a hazard word. Doubt markers (`doubt_phrases`: "?", should, to be, except,
only, but, reported, not checked, 应该, 待确认 …) and stray negators after a safe phrase ("covered: no",
"clear = false") make an otherwise safe statement Verification Required; they never downgrade a Hazard.

**Positive confirmation (rule v1.3, SPEC §14.1–14.2).** A record is Safe only if BOTH the observed
condition and the note consist of explicit safe statements plus filler for the record's issue type:
`safe_filler.common` (articles, "fully / securely / checked", 6/F, 已 / 均 / 的 …), `safe_filler.floor_opening`
(cover materials, "marked", "fixed", guard-rail / toe-board words, O1–O3, 洞口 / 盖板 / 牢固 …) or
`safe_filler.access_route` (corridor / route / exit words, R1–R3, 通道 / 走廊), the multi-word
`safe_filler_phrases` ("in place", "marked HOLE", "around the opening", "full length") and punctuation.
Words that can describe a partial state or an object in a corridor (edge, side, around, over, hole, part …)
are not fillers, and cover materials are fillers for openings only ("clear, steel plates" is not Safe).
Anything else in either field — "plywood cracked in the middle", "cardboard", "ladder left in the middle",
"有杂物", numbers, ✗ — gives Verification Required (`UNCERTAIN_CONDITION`, evidence = the first non-filler
span). An instruction is not an observation: "clear the corridor", "clear it now", "clear corridor" (a safe
cue used as a verb, `instruction_form`) → Verification Required. A note can never turn a non-Safe record
into Safe.

**Inadequate cover materials.** `override_hazard_phrases` (cardboard, plastic sheet, tarpaulin, 纸板,
塑料布 …) are matched in normalised form (case, spaces, hyphens and plural s/es ignored: "card-board",
"plastic sheets", "tarps"). A hit makes the record a Hazard when it is in cover context — a word from
`override_scope.cover_context` ("covered", "on top", "made of", "across", 盖 / 放 …) within four words,
anywhere in a Chinese text — or when the record states no other condition ("covered" + note "made of
cardboard" or "洞口上放了纸板" → Hazard). A negated mention ("no cardboard used", "not cardboard") gives
Verification Required instead; `override_scope.exceptions` ("steel fabric", "permit paper") do not count,
and any other mention outside cover context ("covered" + note "Cardboard.") still prevents Safe (positive
confirmation).

**Timestamps:** `YYYY-MM-DD HH:MM[:SS]`, ISO 8601 (time zones converted to Hong Kong time),
`YYYY/MM/DD HH:MM` and **`DD/MM/YYYY HH:MM` (Hong Kong day-first: `11/12/2026` = 11 December)**.
Records later than the as-of time — or than the current time when no as-of time is set — are
`FUTURE_TIMESTAMP`, so a mistyped year cannot hide anything.

**Current records:** for each location the latest record whose own reason is OK or a condition
reason is current and supersedes earlier ones. Records with a location, type or time problem
(`MISSING/UNMATCHED_LOCATION`, `TYPE_MISMATCH`, `INVALID/FUTURE_TIMESTAMP`, `STALE_RECORD`) never
supersede and stay current, and the location status is the worst current finding.

## Priority (P1–P4)

Every finding gets a deterministic priority from its status, reason and BIM data (`checklist.json` →
`priority`, SPEC §13.1); the LLM never sets or changes it.

| Level | When | Response |
|---|---|---|
| **P1 Immediate** | Hazard at a floor opening with a fall of ≥ 2 m (or unknown fall height: fail-safe) | Stop access now and make it safe before work resumes |
| **P2 Urgent** | Hazard at an access route, or at an opening with a fall < 2 m | Fix within the current shift |
| **P3 Verify** | Unknown / partial / conflicting / uncertain condition, or a stale record | Inspect on site before use |
| **P4 Record** | Missing / unmatched location, type mismatch, unreadable or future timestamp | Correct the record and re-run |

Within a level: floor openings before access routes, then higher BIM consequence (fall height; rooms
served by the corridor), then the older record. Each finding carries `priority`, `priority_label`,
`priority_reason` (a sentence with the BIM numbers, e.g. *"Uncovered 800 x 600 mm opening with a 3.0 m
fall to 5/F (>= 2 m, Cap. 59I r.38B)"*) and `rank`. The app, the PDF and the agent all show the
**priority action list** sorted by rank. Covers of non-structural material (cardboard, plastic sheet,
tarpaulin, 纸板, 塑料布 …; `override_hazard_phrases`) are a Hazard whatever else the record says.

## Regulatory traceability and interfaces

* **Regulations tab**, the PDF and [docs/REGULATORY_MATRIX.md](docs/REGULATORY_MATRIX.md) show the matrix
  rule → recorded condition → status → priority → clause (Cap. 59I r.38A/38B, LD guidance, OSHA) →
  requirement → action → source URL, generated from `checklist.json`
  (`python scripts/write_regulatory_matrix.py`).
* [docs/INTERFACES.md](docs/INTERFACES.md) documents the user interface and the data interfaces (CSV
  schemas, `bim_context.json`, agent tool JSON schemas, Finding fields, LLM providers, BCF mapping, IDS).
  It is generated from the code (`python scripts/write_interfaces.py`); a test fails if it drifts.

## LLM providers and API keys (DeepSeek by default)

Keys are read from function arguments (the app passes its password field as an argument), then
environment variables, then a git-ignored `.env` file in the project root. Keys are never logged,
printed or written to disk by the app, and are removed from error messages.

| Provider | Variables | Default model |
|---|---|---|
| **DeepSeek** | `DEEPSEEK_API_KEY`, optional `DEEPSEEK_MODEL`, `DEEPSEEK_BASE_URL` (default `https://api.deepseek.com`) | `deepseek-flash` |
| OpenAI | `OPENAI_API_KEY`, optional `OPENAI_MODEL`, `OPENAI_BASE_URL` | `gpt-4o-mini` |
| Qwen / DashScope (OpenAI-compatible) | `OPENAI_API_KEY` = DashScope key, `OPENAI_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1` (or provider `qwen`) | `qwen-plus` |
| Anthropic | `ANTHROPIC_API_KEY`, optional `ANTHROPIC_MODEL` | `claude-sonnet-5-5` |

```powershell
# Windows PowerShell (current session only)
$env:DEEPSEEK_API_KEY = "sk-..."
streamlit run app/streamlit_app.py
```

```bash
# Linux / macOS
export DEEPSEEK_API_KEY="sk-..."
```

Or create `.env` in the project root (already listed in `.gitignore`; never commit it):

```
DEEPSEEK_API_KEY=sk-...
# DEEPSEEK_MODEL=deepseek-flash
```

DeepSeek uses the OpenAI SDK. Its thinking mode is **off** by default
(`extra_body={"thinking": {"type": "disabled"}}`); the app's *Thinking mode* checkbox (or
`--thinking` in `run_evaluation.py`) turns it on, and the client then stores and re-sends each
assistant `reasoning_content`, which DeepSeek requires when tools are used. When `DEEPSEEK_API_KEY` is
available the app selects DeepSeek automatically (provider order: DeepSeek, OpenAI-compatible,
Anthropic, Offline). If a call fails, the error is shown and **Run with the offline planner** repeats
the request without a key. Evaluate with DeepSeek:
`python scripts/run_evaluation.py --mode agent --provider deepseek --repeats 3`.

## Web app

Launch: `streamlit run app/streamlit_app.py` (opens at http://localhost:8501). The extended sample is
checked on load, so every tab shows results immediately.

* **Overview** — workflow, design principles, data-flow figure (`docs/figures/fig_architecture.png`
  when present), interface summary, registry with GlobalIds and BIM context.
* **Run inspection** — extended / core / adversarial sample or CSV upload (UTF-8 or GBK; slash dates
  DD/MM/YYYY). Choosing a sample applies its evaluation settings (as-of time, max age). Status tiles,
  **priority action list (P1→P4 with response times)**, location status, plan coloured by status,
  all findings with status and priority chips, and an expandable traceability chain per finding.
* **AI agent** — provider (DeepSeek, OpenAI-compatible, Anthropic, offline), key, model, thinking mode;
  example requests (also Chinese); answer with findings table and ranked action list, tool-call trace,
  guardrail result. Offline answers are cached.
* **Regulations** — regulatory traceability matrix, checklist items with sources, priority levels.
* **Reports** — CSV, PDF, BCF 2.1 (`issues.bcfzip`, one topic per non-Safe finding linked to the IFC
  GlobalId) and JSON downloads.
* **Evaluation** — all three sets against the answer key (shown on load), false-safe count first.

## Evaluation

`python scripts/run_evaluation.py --set all --mode both --write-docs` runs the pipeline once per
(as-of, max age) pair of each set, scores the 63 answer-key cases on six fields (location, status,
checklist, action, reason, priority), runs the agent per case ("Check <id>"), writes
`outputs/evaluation/<timestamp>/{results.csv, metrics.json, report.md}` and regenerates
[docs/EVALUATION.md](docs/EVALUATION.md). Three sets: core (T01–T06), extended (E01–E30) and
adversarial (A01–A27: hyphenated / zero-width negatives, negated and hedged safe phrases, Chinese
negators, typo years, day-first dates, cardboard / plastic-sheet covers). Current result: **63/63 cases
correct on all six fields in both pipeline and offline-agent mode; false Safe = 0; false alarms = 0.**
Exit codes: 1 = a false Safe occurred, 2 = the chosen LLM provider cannot be used (no key / SDK),
3 = provider errors during agent cases.

## Folder map

```
group8_bim_safety/
├── app/streamlit_app.py          web app (6 tabs)
├── data/                         IFC model, registry, checklist, records (core / extended / adversarial),
│                                 answer key, BIM context, IDS
├── docs/                         SPEC.md, BIM_METHOD.md, figures/; generated: EVALUATION.md,
│                                 REGULATORY_MATRIX.md, INTERFACES.md
├── outputs/                      demo/ (sample deliverables) and evaluation/<timestamp>/ (git-ignored)
├── scripts/
│   ├── run_demo.py               pipeline + offline agent on a sample set → outputs/demo/
│   ├── run_evaluation.py         answer-key evaluation, --write-docs
│   ├── write_regulatory_matrix.py  checklist.json → docs/REGULATORY_MATRIX.md
│   ├── write_interfaces.py       code → docs/INTERFACES.md
│   ├── ifc_to_registry.py        IFC → registry CSV
│   ├── build_bim_context.py      IFC → data/bim_context.json
│   └── check_ids.py              IDS check of the model
├── src/bimsafe/
│   ├── config.py  models.py      paths / defaults; Finding, InspectionRecord, Location
│   ├── registry.py records.py checklist.py   validated loaders
│   ├── normalize.py rules.py pipeline.py     condition normalisation, status rules, batch run
│   ├── priority.py regulatory.py interfaces.py   P1–P4 + ranking; regulatory matrix; interface docs
│   ├── bimctx.py presentation.py             defensive BIM-context access; traceability chain
│   ├── evaluation.py evaluation_report.py    scoring, metrics, markdown report
│   ├── ifc_context.py plan_view.py           BIM context builder / 6/F plan renderer
│   ├── agent/  tools.py llm.py planner.py narrative.py guardrails.py agent.py
│   └── report/ csv_export.py pdf.py bcf.py
├── tests/                        pytest suite (no network; SDKs mocked)
├── requirements.txt  pytest.ini  README.md  .gitignore (.env, caches, .venv)
```

## Limitations

* The inspection records are simulated scenarios written for the course, not field data; the
  evaluation shows rule correctness on known cases, not field accuracy.
* The tool checks supplied text records only — it does not inspect the site or read photographs,
  and it does not certify compliance with Cap. 59I or OSHA. A competent person reviews every report.
* Phrase matching covers the checklist's English and Chinese phrases; unseen wording becomes
  *Verification Required* (safe by design, but it can create extra site visits). Rule v1.1 is
  deliberately conservative: "not sure if covered" is a Hazard, "was covered" or "only" in a note is
  Verification Required. Cover materials outside the `override_hazard_phrases` list are taken at
  face value — the material is for the inspector to judge.
* Priorities use the BIM fall height and rooms served; if the BIM context is missing, an uncovered
  opening is P1 (fail-safe) and ranking falls back to record age.
* Implementation choices beyond SPEC §12: the Chinese negator window is 3 characters (so "未完全畅通" is
  caught); an observed condition consisting only of invisible characters is treated as unknown
  instead of falling back to the note. All doubt markers are in `checklist.json`.
* The offline planner is a scripted stand-in for an LLM. LLM runs need an API key, vary between runs
  and should be evaluated with `--repeats k`; their statuses still come from the rules.
* One storey (6/F) and two issue types; BIM context reflects the design model, not the as-built site.
