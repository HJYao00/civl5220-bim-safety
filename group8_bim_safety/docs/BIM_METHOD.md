# BIM method note — IFC context, plan view, BCF and IDS

CIVL 5220 Group 8 · model `data/model/HKUST_GGTv3.ifc` (Revit 2025 export, IFC2X3, length unit mm) · storey 6/F

This note explains how the BIM side of the prototype is derived from the IFC model, with the
numbers obtained on the current model. Everything below is reproducible with

```bash
python scripts/build_bim_context.py      # -> data/bim_context.json  (~9 s)
python scripts/check_ids.py              # -> outputs/ids_report.html (IDS check)
python -m pytest -q tests/test_ifc_context.py tests/test_plan_view.py tests/test_bcf.py tests/test_ids.py
```

## 1. Model facts used

| Item | Value (from the IFC) |
|---|---|
| Storeys | 12 (`Level 0` … `TR/F`); only 6/F fully modelled |
| 6/F elevation | `IfcBuildingStorey.Elevation` = 154 150 mm → **154.15 m**; storey placement world Z also 154.15 m (site/building at Z = 0). Elevation is building-relative, so the plan cut and the BCF clipping plane use the world Z (`storey_world_z_m`); Elevation is used only for the fall height |
| Storey below | 5/F at 151.15 m → **fall height through a 6/F slab opening = 3.00 m** |
| 6/F content | 444 IfcWallStandardCase + 25 IfcWall, 131 IfcDoor, 95 IfcSlab, 1 IfcStair (2 flights + 1 landing), 83 IfcSpace, 38 slab openings |
| Spaces | aggregated under the storey (`IfcRelAggregates`), not contained; `Name` = room number, `LongName` = room name |
| Openings | reach the storey only through their host: opening → `IfcRelVoidsElement` → IfcSlab → storey |
| Coordinates | shared coordinates in metres after tessellation (X ≈ 845 400, Y ≈ 821 500); `TrueNorth` = +Y |
| Grid | the building local axes are rotated 171° (≈ −9° folded); wings A and F are axis-aligned in world X/Y, so plans are drawn in world orientation with north up |

## 2. IFC context (`src/bimsafe/ifc_context.py`, `data/bim_context.json`)

**Geometry.** Only the 818 elements that matter on 6/F (spaces, walls, doors, stair flights/landing,
slab openings, plus the registry elements) are tessellated with `ifcopenshell.geom.iterator`
(`use-world-coords`, single core — two cores were slower on the 2-vCPU dev box: 5.0 s vs 4.7 s).
A footprint is the union of the mesh triangles projected to XY (`shapely.union_all` on a 0.1 mm grid,
then ±2 mm buffer to close hairline cracks). Walls are first clipped at the **plan cut height,
storey + 1.2 m**, so door openings appear as gaps as in an architectural plan; 50 walls lie entirely
above the cut (high-level glazing) and are kept as outlines flagged `above_cut`. XY are stored relative to
`origin = [845375, 821503]` (rounded-down minimum of the 6/F bounds), 3 decimals, polygons simplified at
0.02 m (openings at 0.005 m). JSON size **141 kB**; full build **≈ 9 s** (IFC open 0.3 s, tessellation
≈ 4.7 s, analysis ≈ 3 s). Lengths and areas are converted with `calculate_unit_scale` (length and
`AREAUNIT`). The build stops with an error if a registry element is not on 6/F, which also covers
openings through their host slab. It also stops on a duplicate location id or an unknown GlobalId.
The output is deterministic: if a rebuild only differs in `generated_at`, the previous time stamp
is kept, so an unchanged model gives a byte-identical file (`source_ifc_sha256` records the model
used). A test checks that the committed JSON equals a fresh build.

**Floor openings O1–O3.** Containing room = IfcSpace whose footprint contains the opening centroid
(smallest such space). Size from `BaseQuantities` Width × Height; host from `IfcRelVoidsElement`.

| Loc | GlobalId | Containing IfcSpace | Host slab (type) | Size | Fall height | Room entered from |
|---|---|---|---|---|---|---|
| O1 | 0YWDdPAyLlRBE3flZFFRfw | EL/ELV ROOM **604** | Generic 50mm (50 mm) | 800 × 600 mm | 3.0 m to 5/F | REFUSE RM 602 |
| O2 | 1aPabvCjuwvjd5BzrGiGeB | EL/ELV ROOM **606** | Generic 50mm (50 mm) | 800 × 600 mm | 3.0 m to 5/F | BEDROOM F602 |
| O3 | 3MIGBhJnz7nhekFN7v3VOM | REFUSE RM **602** | 200x200 Non Slip Homogeneous Floor (50 mm) | 800 × 600 mm | 3.0 m to 5/F | CORRIDOR-A/B/C (R1/R2/R3), 601, 604 |

The model confirms the rooms named in the registry. The world centroids agree with
`bim_locations_details.csv` to < 5 cm. The openings are rotated about 81° in world coordinates, so their
world bounding box is 0.72 × 0.88 m although the opening is 800 × 600 mm.

**Access routes R1–R3.** Adjacent spaces are within 0.4 m of the corridor footprint. Corridor doors
are doors whose footprint touches the corridor grown by 0.4 m. *Rooms served* starts from the SPEC
rule (an adjacent space touching one of those doors, door grown by 0.4 m) and is then refined:
the door must connect the corridor and that room. To check this, the door footprint's minimum
rotated rectangle gives the wall normal, and points 0.25 m / 0.5 m beyond each door face are tested
against the space footprints. The refinement removes rooms that only touch a door near a corner.
On CORRIDOR-C this drops COMMUNAL LAUNDRY 601, whose door opens onto the central lobby; the SPEC-rule
list is kept as `rooms_served_spec_rule`. *Nearest stair* is the straight-line distance from the
corridor footprint to the IfcStairFlight footprints of the IfcStair (one stair on 6/F, central east core).

| Loc | Space | Area (NetFloorArea) | Adjacent spaces | Doors touching / opening onto it | Rooms served | Nearest stair |
|---|---|---|---|---|---|---|
| R1 | R-01 CORRIDOR-A | 17.67 m² | 14 | 20 / 20 | **14**: BEDROOM A601–A612, TOILET A, REFUSE RM 602 | 3.8 m |
| R2 | R-02 CORRIDOR-B | 18.12 m² | 7 | 8 / 7 | **7**: BEDROOM B601–B606, REFUSE RM 602 | 4.4 m |
| R3 | R-03 CORRIDOR-C | 17.69 m² | 15 | 20 / 20 | **14**: BEDROOM C601–C612, TOILET C, REFUSE RM 602 | 3.8 m |

On R1 and R3, the six extra doors open onto pipe-duct cupboards, which are not IfcSpaces. Each
location has a one-line `summary`, which is shown to inspectors and passed to the LLM, for example:
`800 x 600 mm slab opening in EL/ELV ROOM 604 (host slab: Generic 50mm, 50 mm thick), 6/F; fall height
to 5/F approx. 3.0 m (>= 2 m threshold of Cap. 59I r.38B); room entered from REFUSE RM 602`. The text is
ASCII only (`>=`, `approx.`, `m2`) so that it prints correctly with the Helvetica PDF font.

## 3. Plan view (`src/bimsafe/plan_view.py`)

The plan is drawn with matplotlib on an Agg canvas: a `Figure` without pyplot, so there is no global
state and no network access. Rooms are drawn as light outlines and walls in dark grey; doors, stair
flights and the 35 other slab openings larger than 0.3 m are shown for context. Corridors R1–R3 are
filled with their status colour, and the openings are drawn to true size inside a status marker.
The SPEC colours are Safe #2E7D32, Hazard #C62828 and Verification Required #F9A825. "No record"
is drawn in dark grey #616161, so white label text keeps a contrast above 4.5:1. An unrecognised,
non-empty status value is drawn as Verification Required, never as Safe or no record. Red and green are hard to tell apart for colour-blind readers, so status is never shown by
colour alone:
- every label carries the status word (`O2 HAZARD`);
- corridors are hatched (`////` for Hazard, `....` for Verify);
- opening markers use different shapes (○ safe, △ hazard, ◇ verify).
The full sheet adds two enlarged details of the cores that contain the openings (A: O1 and O3 in the
east core; B: O2 in the west core), because an 800 mm opening is only about 1 mm wide on a
whole-floor plan. Labels are placed by a deterministic greedy search that keeps them inside the
axes and away from other labels, markers, the scale bar and the north arrow. `render_crop` and
`crop_png_bytes` produce the BCF snapshots; a whole-floor crop (unmatched location) has no room
names. The module never calls `matplotlib.use`: every figure is a bare `Figure` with its own Agg
canvas, so the user's backend is left alone (Jupyter inline, `MPLBACKEND`).

Two layouts are available:
- **`layout="sheet"`** (default): 11 × 7 in landscape, for the app and the slides. Sample output:
  `outputs/plan_6F_sample.png`.
- **`layout="report"`**: portrait, drawn 1:1 for **170 × 209 mm** (see `report_layout_size_mm`).
  The main plan is on top, the two details sit side by side below it, and the legend takes two rows.
  Printed at 170 mm width, status labels are 7.2–7.5 pt, the legend is 6.8 pt, and room names
  (only in the details) are 5.2 pt. The PDF should call
  `plan_png_bytes(ctx, statuses, layout="report", dpi=200)` and place the image at 170 mm width.

## 4. BCF 2.1 (`src/bimsafe/report/bcf.py`)

The export contains one topic per current Hazard or Verification Required finding; `include_safe`
adds closed "Information" topics. Each topic folder holds `markup.bcf`, `viewpoint.bcfv` and
`snapshot.png`:
- **Markup.** Title `"<status>: <location_name> (<inspection_id>)"`, TopicType `Issue` or
  `Request for Verification`, TopicStatus `Open`, Priority, and Labels for the issue type and
  checklist id. The Description holds the finding, action, checklist reference, timestamp and BIM
  summary, and a Comment carries the action.
- **Viewpoint.** The selected component is `IfcGuid = element_id` and is coloured with the status
  colour. `ViewSetupHints` turns openings or spaces on, since viewers usually hide them.
- **Status.** Only a finding whose status is exactly `Safe` is treated as safe. Any unrecognised
  status (`"HAZARDOUS"`, `""`, `None`, …) gives a "Verification Required" topic that names the
  original value, and a warning is logged. If rendering a snapshot fails, the exception is logged
  and the topic is still written, without `snapshot.png`.
- **Time stamps.** Naive time stamps are Hong Kong local time and are written as `+08:00`; the
  `tz` parameter can change this.
- **Camera.** A `PerspectiveCamera` in **world** coordinates (context origin added back) sits above
  the element centroid, looking down: direction (0,0,−1), up vector (0,1,0), field of view 60°.
  The height is chosen to frame the element plus 3 m: 6.0 m above an opening, about 18 m above a
  corridor.
- **Clipping plane.** A clipping plane at the storey's world Z + 1.2 m hides the floors above, so
  the viewer opens on a 6/F plan cut.

A finding without an element (unmatched location) still produces a valid topic: there is no
component selection, and the camera shows the whole storey. Writing a GUID never fails:
- Topic, viewpoint and comment GUIDs come from uuid4; a seeded `random.Random` can be injected for
  reproducible tests.
- The zip has fixed entry timestamps.
- Characters that XML does not allow are removed.

Every XML file is validated in the tests against the official XSDs (`buildingSMART/BCF-XML`,
branch `release_2_1`, vendored in `tests/schemas/bcf21/`).

## 5. IDS (`data/requirements.ids`, `scripts/check_ids.py`)

The IDS file is written to IDS 1.0 and validated against the official `ids.xsd`
(`buildingSMART/IDS`, `Schema/ids.xsd`, version 1.0.0, vendored in `tests/schemas/ids/`). It has
10 specifications, all with `ifcVersion="IFC2X3"`, and each has applicability `minOccurs="1"`, so the
specified element must exist:

| Id | Requirement | Applicable | Result |
|---|---|---|---|
| BIM-01 | IfcBuildingStorey `Name = 6/F` exists and has `Elevation` | 1 | PASS |
| BIM-02 | every IfcSpace is aggregated in a storey, has `Name`, `LongName`, `BaseQuantities.NetFloorArea > 0` | 83 | PASS |
| BIM-03 | spaces with `LongName` ~ `CORRIDOR-[A-Z]` have `Name` ~ `R-[0-9]{2}` and NetFloorArea > 0 | 6 | PASS |
| BIM-04…06 | registry IfcSpace GlobalIds of R1–R3 exist with Name R-01…R-03 / LongName CORRIDOR-A…C | 1 each | PASS |
| BIM-07…09 | registry IfcOpeningElement GlobalIds of O1–O3 exist, void an `IFCSLAB` (FLOOR) and have BaseQuantities Width and Height in (0.3, 5] m | 1 each | PASS |
| BIM-10 | the 6/F IfcStair (GlobalId 2THaoB6wX1sOD09lVWfkTm) exists and is contained in an IfcBuildingStorey | 1 | PASS |

**Result: the model passes 10/10 specifications** (IfcTester 0.9, about 0.4 s). IfcTester converts
the model's millimetre quantities to the SI values used in the IDS; the 800 mm width passes the
`≤ 5 m` bound, which confirms the conversion. The rule "opening voids a slab" is expressed with
`partOf relation="IFCRELVOIDSELEMENT IFCRELFILLSELEMENT"`, which IfcTester evaluates for an
IfcOpeningElement as the element it voids. IfcTester 0.9 does not read the `identifier` attribute,
so `check_ids.py` takes the id (`BIM-xx`) from the specification name. Two negative tests check
that the IDS can fail:
- changing an O1 GUID in the IDS makes BIM-07 fail;
- changing the **model** (R2 renamed, 6/F stair re-created with a new GlobalId) makes BIM-05 and
  BIM-10 fail.

**IDS limitation.** IDS 1.0 `partOf` facets can name the class of the related element but not its
`Name`. As a result, the IDS cannot say "the host slab is on 6/F" or "the stair is on 6/F": moving
O1's host slab to 5/F would still pass the IDS. Storey membership of registry elements is therefore
enforced by `build_bim_context(require_storey=True)`, which stops with an error. BIM-10 pins the
stair's GlobalId, so deleting the 6/F stair is caught even though the model also has stairs on
other storeys.

## 6. Caveats about the model data

- The IfcSpace **"REFUSE RM 602"** (32.5 m²) covers the whole east central lobby, including the stair
  and the lift lobby. As a result it is "served" by all three registry corridors and contains O3. In
  the same way, **"BEDROOM F602"** (97.5 m²) is the west lobby polygon, so the room of O2 (606) is
  reported as entered from "BEDROOM F602". These are naming issues in the Revit rooms; the context
  reports them exactly as modelled.
- O1–O3 have no IFC `Name` (only `Tag` = Revit element id). Other openings have mis-decoded Revit
  names (for example `¥°å:Bedroom:4942563:2`) and some have no BaseQuantities. Names are kept raw and
  never parsed for meaning.
- The 35 non-registry slab openings (0.35 × 0.6 m up to about 1.2 × 3.0 m) cut the "Bedroom" floor
  slabs. They are drawn for context only; whether they are real voids has not been checked.
- Stair distance is a straight-line distance, not a walking distance. 6/F has only one IfcStair
  (central east core), so all three corridors refer to it.
