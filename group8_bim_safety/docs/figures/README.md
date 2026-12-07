# Figure pack (final report and slides)

All figures are drawn for a 170 mm text width (A4 portrait) and saved as PNG (300 dpi) and SVG.
They use one font (DejaVu Sans) and text of at least 7 pt at print size. Colours are the project
status colours (Safe #2E7D32, Hazard #C62828, Verification Required #F9A825), the priority colours
from `data/checklist.json` (`priority.levels`) and grey neutrals.

Regenerate every figure from the repository data (matplotlib only, no network; IfcOpenShell and
IfcTester are needed for figures 2, 6 and 7). The output is byte-identical between runs:

```bash
python scripts/make_figures.py                      # all figures -> docs/figures/
python scripts/make_figures.py --only fig_priority  # one figure
```

| File | Size (mm) | Caption |
|---|---|---|
| `fig_architecture` | 170 × 133 | System architecture. (a) BIM preparation produces the location registry and the BIM context. (b) Deterministic checking is the only place a status or a priority (P1–P4) is decided. (c) The AI agent explains: it calls the checking tools, and its answer passes a guardrail before it is shown. |
| `fig_bim_workflow` | 170 × 151 | BIM data preparation for 6/F, from model review to the IDS check, with the numbers obtained on HKUST_GGTv3.ifc: 38 slab openings and 83 spaces on 6/F, 6 registry locations, 724 tessellated elements, 10/10 IDS specifications passed. |
| `fig_data_interfaces` | 170 × 181 | Data interfaces: who writes and who reads each file, schema and API. Outward interfaces serve people (PDF, CSV, JSON), BIM software (BCF 2.1) and model authors (IDS 1.0). |
| `fig_traceability` | 170 × 119 | One finding traced end to end (record T02): inspection record → registry O2 → IFC GlobalId 1aPabvCjuwvjd5BzrGiGeB in EL/ELV ROOM 606 → 800 × 600 mm opening with a 3.0 m fall to 5/F → rule FO-01 (Cap. 59I r.38B) → Hazard → P1 Immediate → install protection → PDF row and BCF topic. |
| `fig_priority` | 170 × 169 | Priority model (checklist.json v1.2). Fixed rules map the status, the reason code and BIM data (fall height, rooms served) to P1 Immediate, P2 Urgent, P3 Verify, P4 Record or "-" None, each with a response time and a regulatory anchor. The LLM never sets a priority. |
| `fig_bcf_viewpoint` | 170 × 104 | The BCF 2.1 topic for T02 as an inspector opens it. Left: the IFC model rendered from the exported perspective camera above O2, with the section plane at +155.35 m and the selected opening coloured in the status colour. Right: the topic and viewpoint fields of the exported files. |
| `fig_ids` | 170 × 130 | IDS 1.0 information requirements checked with IfcTester. All 10 specifications pass on the delivered model. Mutation tests on copies of the model show that a removed corridor name (BIM-02, BIM-05) and a re-created stair (BIM-10) are caught. |

Sources of the numbers:
- `data/bim_locations.csv`, `data/inspections_core.csv`, `data/checklist.json`, `data/bim_context.json`;
- `data/requirements.ids` and the IfcTester results on `data/model/HKUST_GGTv3.ifc`;
- the BCF writer `src/bimsafe/report/bcf.py`;
- the agent tool names and Finding fields, read (not imported) from `src/bimsafe/agent/tools.py` and
  `src/bimsafe/models.py`.

The Revit settings of the shaft openings (base −100 mm, height 300 mm) and the statements about the
v2 model (no corridor rooms) come from the team's modelling notes. The IFC itself only stores the
50 mm cut through the slab.

Figures that need pipeline results (status plan, evaluation chart) are made separately.
