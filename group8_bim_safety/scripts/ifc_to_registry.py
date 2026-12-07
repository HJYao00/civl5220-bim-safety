"""
IFC -> BIM location registry (CSV) for the Group 8 safety-inspection prototype.

Two steps:

1) List candidates on one floor (slab openings + spaces), so you can pick locations:
     python ifc_to_registry.py candidates HKUST_GGT.ifc --storey "6/F" [--baseline older.ifc]
   -> candidates_6F.csv  (open in Excel, compare with the model viewer)

2) Build the registry from your manual selection:
     python ifc_to_registry.py build HKUST_GGT.ifc selection.csv
   -> bim_locations.csv          (the file for the app: exactly 7 columns)
   -> bim_locations_details.csv  (evidence for the report: host slab, coordinates, size)

selection.csv columns:  location_id, global_id, name
   e.g.  R1, 29UWRDDafB_hvUbgmoGFfw, Access Route A (6/F CORRIDOR-A)
   A global_id starting with MOCK- is kept as a placeholder row (source = mock).
issue_type is derived from the IFC class:
   IfcOpeningElement -> floor_opening,  IfcSpace -> access_route
"""
import argparse
import csv
import os
import sys

import ifcopenshell
import ifcopenshell.geom
import ifcopenshell.util.element as ue
import ifcopenshell.util.unit as uu

REGISTRY_COLUMNS = ["location_id", "floor", "element_id", "element_type",
                    "name", "issue_type", "source"]
ISSUE_BY_CLASS = {"IfcOpeningElement": "floor_opening", "IfcSpace": "access_route"}


# ---------- helpers ----------
def storey_of(el):
    """Walk up containment / aggregation until an IfcBuildingStorey is found."""
    seen = 0
    cur = el
    while cur is not None and seen < 10:
        if cur.is_a("IfcBuildingStorey"):
            return cur
        nxt = ue.get_container(cur) or ue.get_aggregate(cur)
        if nxt is None and cur.is_a("IfcOpeningElement") and cur.VoidsElements:
            nxt = cur.VoidsElements[0].RelatingBuildingElement  # opening -> host
        cur = nxt
        seen += 1
    return None


def host_of(opening):
    if opening.is_a("IfcOpeningElement") and opening.VoidsElements:
        return opening.VoidsElements[0].RelatingBuildingElement
    return None


def revit_mark(el):
    """Revit 'Mark'/'标记' if it was exported as a property (optional)."""
    try:
        for pset in ue.get_psets(el).values():
            for k in ("Mark", "标记"):
                if k in pset and pset[k] not in (None, ""):
                    return str(pset[k])
    except Exception:
        pass
    return ""


_settings = None


def bbox(el):
    """World-coordinate bounding box (metres): centre xyz and size xyz. Empty if no geometry."""
    global _settings
    if _settings is None:
        _settings = ifcopenshell.geom.settings()
        _settings.set("use-world-coords", True)
    try:
        shape = ifcopenshell.geom.create_shape(_settings, el)
        v = shape.geometry.verts
        xs, ys, zs = v[0::3], v[1::3], v[2::3]
        lo = (min(xs), min(ys), min(zs))
        hi = (max(xs), max(ys), max(zs))
        c = [round((a + b) / 2, 2) for a, b in zip(lo, hi)]
        s = [round(b - a, 2) for a, b in zip(lo, hi)]
        return c, s
    except Exception:
        return ["", "", ""], ["", "", ""]


def read_csv_any(path):
    for enc in ("utf-8-sig", "gbk"):  # Excel on Chinese Windows may save as GBK
        try:
            with open(path, newline="", encoding=enc) as fh:
                return list(csv.DictReader(fh))
        except UnicodeDecodeError:
            continue
    sys.exit(f"Cannot decode {path}; save it as 'CSV UTF-8' in Excel.")


def _unit_scales(el):
    """(project length unit -> mm, project area unit -> m2) for the element's model."""
    try:
        model = el.file if hasattr(el, "file") else el.wrapped_data.file
        return uu.calculate_unit_scale(model) * 1000.0, uu.calculate_unit_scale(model, "AREAUNIT")
    except Exception:
        return 1.0, 1.0  # assume mm / m2 (Revit default)


def quantities(el):
    """Opening width x height (mm) from BaseQuantities; space floor area (m2) - unit aware."""
    w = h = area = ""
    to_mm, to_m2 = _unit_scales(el)
    try:
        for name, pset in ue.get_psets(el).items():
            if el.is_a("IfcOpeningElement") and name == "BaseQuantities":
                w = round(float(pset.get("Width") or 0) * to_mm)
                h = round(float(pset.get("Height") or 0) * to_mm)
            if el.is_a("IfcSpace"):
                for k in ("NetFloorArea", "GrossFloorArea", "Area", "面积"):
                    if k in pset and not area:
                        area = round(float(pset[k]) * to_m2, 2)
    except Exception:
        pass
    return w, h, area


def describe(el):
    st = storey_of(el)
    host = host_of(el)
    c, s = bbox(el)
    qw, qh, qa = quantities(el)
    return {
        "global_id": el.GlobalId,
        "ifc_class": el.is_a(),
        "ifc_name": el.Name or "",
        "long_name": getattr(el, "LongName", "") or "",
        "revit_mark": revit_mark(el),
        "revit_element_id": getattr(el, "Tag", "") or "",  # Revit: Manage > Select by ID
        "storey": st.Name if st else "",
        "host_global_id": host.GlobalId if host else "",
        "host_class": host.is_a() if host else "",
        "host_name": (host.Name or "") if host else "",
        "centre_x_m": c[0], "centre_y_m": c[1], "centre_z_m": c[2],
        "bbox_x_m": s[0], "bbox_y_m": s[1], "bbox_z_m": s[2],
        "opening_w_mm": qw, "opening_h_mm": qh, "space_area_m2": qa,
    }


# ---------- commands ----------
def cmd_candidates(args):
    f = ifcopenshell.open(args.ifc)
    storeys = [s.Name for s in f.by_type("IfcBuildingStorey")]
    if args.storey not in storeys:
        sys.exit(f"Storey '{args.storey}' not found. Storeys in file: {storeys}")
    rows = []
    for o in f.by_type("IfcOpeningElement"):
        h = host_of(o)
        if h is None or not h.is_a("IfcSlab"):
            continue  # keep only openings cut in floors/slabs
        st = storey_of(o)
        if st and st.Name == args.storey:
            rows.append(describe(o))
    for sp in f.by_type("IfcSpace"):
        st = storey_of(sp)
        if st and st.Name == args.storey:
            rows.append(describe(sp))
    if args.baseline:
        old = {e.GlobalId for t in ("IfcOpeningElement", "IfcSpace")
               for e in ifcopenshell.open(args.baseline).by_type(t)}
        for r in rows:
            r["new_vs_baseline"] = "NEW" if r["global_id"] not in old else ""
    out = args.out or f"candidates_{args.storey.replace('/', '')}.csv"
    with open(out, "w", newline="", encoding="utf-8-sig") as fh:  # BOM so Excel shows Chinese
        w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()) if rows else ["global_id"])
        w.writeheader()
        w.writerows(rows)
    n_op = sum(r["ifc_class"] == "IfcOpeningElement" for r in rows)
    print(f"{out}: {n_op} slab openings, {len(rows) - n_op} spaces on {args.storey}")


def cmd_build(args):
    f = ifcopenshell.open(args.ifc)
    sel = read_csv_any(args.selection)
    need = {"location_id", "global_id", "name"}
    if not sel or not need.issubset(sel[0].keys()):
        sys.exit(f"{args.selection} must have columns: {sorted(need)}")

    registry, details, errors = [], [], []
    seen_ids = set()
    floors = set()
    mocks = []
    for i, r in enumerate(sel, start=2):
        loc = r["location_id"].strip()
        gid = r["global_id"].strip()
        if not loc or not gid:
            errors.append(f"row {i}: empty location_id or global_id")
            continue
        if loc in seen_ids:
            errors.append(f"row {i}: duplicate location_id {loc}")
        seen_ids.add(loc)
        if gid.upper().startswith("MOCK-"):
            mocks.append({"location_id": loc, "element_id": gid, "name": r["name"].strip(),
                          "issue_type": "floor_opening" if loc.upper().startswith("O") else "access_route",
                          "element_type": "IfcOpeningElement" if loc.upper().startswith("O") else "IfcSpace"})
            continue
        try:
            el = f.by_guid(gid)
        except Exception:
            errors.append(f"row {i} {loc}: GlobalId {gid} not in IFC file")
            continue
        cls = el.is_a()
        if cls not in ISSUE_BY_CLASS:
            errors.append(f"row {i} {loc}: {gid} is {cls}; expected IfcOpeningElement or IfcSpace")
            continue
        d = describe(el)
        if cls == "IfcOpeningElement" and d["host_class"] != "IfcSlab":
            errors.append(f"row {i} {loc}: opening is hosted by {d['host_class'] or 'nothing'}, not a slab")
        if not d["storey"]:
            errors.append(f"row {i} {loc}: no building storey found")
        floors.add(d["storey"])
        registry.append({
            "location_id": loc,
            "floor": d["storey"],
            "element_id": gid,
            "element_type": cls,
            "name": r["name"].strip() or d["long_name"] or d["ifc_name"],
            "issue_type": ISSUE_BY_CLASS[cls],
            "source": f"ifc:{os.path.basename(args.ifc)}",
        })
        details.append({"location_id": loc, **d})

    if len(floors) > 1:
        errors.append(f"selected locations are on several floors: {sorted(floors)} (scope is one floor)")
    floor = sorted(floors)[0] if floors else ""
    for m in mocks:  # placeholders: same floor as the real rows, clearly marked as mock
        registry.append({"location_id": m["location_id"], "floor": floor, "element_id": m["element_id"],
                         "element_type": m["element_type"], "name": m["name"],
                         "issue_type": m["issue_type"], "source": "mock"})
        details.append({"location_id": m["location_id"], "global_id": m["element_id"],
                        "ifc_class": m["element_type"], "storey": floor,
                        "ifc_name": "PLACEHOLDER - not yet in IFC"})
    registry.sort(key=lambda r: r["location_id"])
    details.sort(key=lambda r: r["location_id"])
    if errors:
        print("NOT written - fix these first:")
        for e in errors:
            print("  -", e)
        sys.exit(1)

    out = args.out
    with open(out, "w", newline="", encoding="utf-8") as fh:  # plain UTF-8 for the Python app
        w = csv.DictWriter(fh, fieldnames=REGISTRY_COLUMNS)
        w.writeheader()
        w.writerows(registry)
    det = os.path.splitext(out)[0] + "_details.csv"
    with open(det, "w", newline="", encoding="utf-8-sig") as fh:
        cols = list(dict.fromkeys(k for d in details for k in d))
        w = csv.DictWriter(fh, fieldnames=cols)
        w.writeheader()
        w.writerows(details)
    print(f"OK: {out} ({len(registry)} locations) and {det}")
    for r in registry:
        print(f"  {r['location_id']:4} {r['floor']:6} {r['element_type']:18} {r['element_id']}  {r['name']}")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("candidates", help="list slab openings and spaces on one storey")
    c.add_argument("ifc")
    c.add_argument("--storey", required=True, help='storey name exactly as in IFC, e.g. "6/F"')
    c.add_argument("--baseline", help="older IFC; elements not in it are marked NEW")
    c.add_argument("-o", "--out")
    b = sub.add_parser("build", help="build bim_locations.csv from selection.csv")
    b.add_argument("ifc")
    b.add_argument("selection")
    b.add_argument("-o", "--out", default="bim_locations.csv")
    a = p.parse_args()
    cmd_candidates(a) if a.cmd == "candidates" else cmd_build(a)


if __name__ == "__main__":
    main()
