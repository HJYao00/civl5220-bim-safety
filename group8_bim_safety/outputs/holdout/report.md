# Evaluation report

**Result:** pipeline: 5/8 case runs correct on all six fields (location, status, checklist, action, reason, priority); **false Safe = 0**, false alarms = 0.

## Metadata

- Date: 2026-12-07T21:11:35 · bimsafe 1.0.0 · Python 3.11.6 (Linux-6.6.119-49.27.tl4.x86_64-x86_64-with-glibc2.38)
- Code version (sha256 of src/**/*.py): `478d1a85be562527…`
- Mode: pipeline · provider: n/a · model: n/a · repeats: 1
- Checklist version: 1.3 (2026-12-01, priority model + inadequate covers + whole-record positive confirmation)
- Batches (one pipeline run per set and (as_of, max_age_hours) pair): holdout: as_of=none, max_age=none (8 cases)
- Inputs (sha256): records_holdout `records.csv` 6f54c43d9213; answer_key `key.csv` dee6e57c3d64; registry `bim_locations.csv` 98e523555e74; checklist `checklist.json` 55d5141abdb6; bim_context `bim_context.json` 5442a4fa432e

## Metrics

| Metric | overall | set: holdout | access_route | floor_opening |
|---|---|---|---|---|
| Cases | 8 | 8 | 4 | 4 |
| Full pass (location + status + action + priority) | 62.5% | 62.5% | 50.0% | 75.0% |
| All six fields correct | 62.5% | 62.5% | 50.0% | 75.0% |
| Location accuracy | 100.0% | 100.0% | 100.0% | 100.0% |
| Status accuracy | 62.5% | 62.5% | 50.0% | 75.0% |
| Priority accuracy | 62.5% | 62.5% | 50.0% | 75.0% |
| Checklist accuracy | 100.0% | 100.0% | 100.0% | 100.0% |
| Action accuracy | 62.5% | 62.5% | 50.0% | 75.0% |
| Reason accuracy | 62.5% | 62.5% | 50.0% | 75.0% |
| **False Safe (must be 0)** | 0 | 0 | 0 | 0 |
| False alarm (Safe -> Hazard) | 0 | 0 | 0 | 0 |
| Verification Required recall | 100.0% | 100.0% | 100.0% | 100.0% |
| Hazard recall | 66.7% | 66.7% | 0.0% | 100.0% |

Full pass = location, status, action and priority all correct (SPEC §7, §13). False Safe = expected not Safe but got Safe.

## Per-case results

| Case | Set | Mode | Expected (loc / status / checklist / action / reason / priority) | Got | Pass |
|---|---|---|---|---|---|
| H01 | holdout | pipeline | O1 / Safe / FO-01 / none / OK / - | O1 / Verification Required / FO-01 / verify_on_site / UNKNOWN_CONDITION / P3 | FAIL |
| H02 | holdout | pipeline | O2 / Hazard / FO-01 / install_protection / OK / P1 | same | PASS |
| H03 | holdout | pipeline | O3 / Verification Required / FO-01 / verify_on_site / UNKNOWN_CONDITION / P3 | same | PASS |
| H04 | holdout | pipeline | R1 / Safe / AR-01 / none / OK / - | R1 / Verification Required / AR-01 / verify_on_site / UNKNOWN_CONDITION / P3 | FAIL |
| H05 | holdout | pipeline | R2 / Hazard / AR-01 / clear_route / OK / P2 | R2 / Verification Required / AR-01 / verify_on_site / UNKNOWN_CONDITION / P3 | FAIL |
| H06 | holdout | pipeline | R3 / Verification Required / AR-01 / verify_on_site / UNKNOWN_CONDITION / P3 | same | PASS |
| H07 | holdout | pipeline | O2 / Hazard / FO-01 / install_protection / OK / P1 | same | PASS |
| H08 | holdout | pipeline | R1 / Safe / AR-01 / none / OK / - | same | PASS |

## Limitations

The inspection records are simulated scenarios written for this project, not field data, so the scores measure rule correctness on known cases rather than real-world accuracy. Agent-mode results here use the offline scripted planner, which exercises the same tool loop, findings table and guardrail as an LLM but is not an LLM; runs with an OpenAI-compatible or Anthropic model need an API key and, because LLM output varies, should be repeated k times (`--repeats k`) and reported as a distribution. Statuses never depend on the LLM in either mode: they come from the deterministic rules, and every report is reviewed by a competent person.
