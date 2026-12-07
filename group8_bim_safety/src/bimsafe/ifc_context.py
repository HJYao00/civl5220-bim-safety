"""IFC-derived BIM context for the 6/F safety-inspection prototype (SPEC section 4).

The runtime never needs IfcOpenShell: :func:`build_bim_context` is run once by
``scripts/build_bim_context.py`` and its result is committed as ``data/bim_context.json``.
The app, agent and reports read that cache through :func:`load_bim_context`,
:func:`get_location_context` and :func:`context_summary`.

How the context is derived (see ``docs/BIM_METHOD.md`` for the numbers):

* Geometry comes from ``ifcopenshell.geom`` in world coordinates (metres).  Every
  element footprint is the union of its mesh triangles projected to XY.  Walls are first
  clipped at a plan cut height (storey elevation + 1.2 m) so that door openings appear
  as gaps, as in an architectural plan.
* The containing room of a slab opening is the IfcSpace whose footprint contains the
  opening centroid.
* For a corridor IfcSpace: adjacent spaces lie within 0.4 m; its doors are doors whose
  footprint touches the corridor footprint grown by 0.4 m; rooms served are adjacent
  spaces that also touch one of those doors (door grown by 0.4 m); the nearest stair is
  the shortest straight-line distance from the corridor footprint to an
  IfcStair/IfcStairFlight footprint.
* All XY coordinates in the JSON are relative to ``origin`` (rounded-down minimum X/Y of
  the storey), rounded to 3 decimals; Z values stay in world metres.
"""
from __future__ import annotations

import csv
import datetime as _dt
import functools
import json
import math
import os
from pathlib import Path
from typing import Any, Dict, List, Tuple

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONTEXT_PATH = PROJECT_ROOT / "data" / "bim_context.json"
DEFAULT_IFC_PATH = PROJECT_ROOT / "data" / "model" / "HKUST_GGTv3.ifc"
DEFAULT_REGISTRY_PATH = PROJECT_ROOT / "data" / "bim_locations.csv"

SCHEMA_VERSION = 1
GENERATOR = "scripts/build_bim_context.py"

ADJACENCY_TOL_M = 0.4          # spaces / doors closer than this are "touching"
SIMPLIFY_TOL_M = 0.02          # polygon simplification tolerance for the JSON
COORD_DP = 3                   # decimals kept in the JSON
WALL_CUT_HEIGHT_M = 1.2        # plan cut height above the storey elevation
MIN_PLAN_OPENING_M = 0.3       # non-registry slab openings smaller than this are not drawn
UNION_GRID_M = 1e-4            # snapping grid used when merging mesh triangles
FALL_HEIGHT_THRESHOLD_M = 2.0  # fall-height threshold quoted from Cap. 59I r.38B (summary text only)

PLAN_WALL_CLASSES = ("IfcWallStandardCase", "IfcWall")


# ----------------------------------------------------------------------------- runtime API
def ifcopenshell_available() -> bool:
    """Return True when IfcOpenShell can be imported (it is optional at runtime)."""
    try:
        import ifcopenshell  # noqa: F401
    except Exception:  # ImportError, or a broken binary wheel
        return False
    return True


def load_bim_context(path: str | os.PathLike | None = None) -> dict:
    """Load the cached BIM context JSON (``data/bim_context.json`` by default).

    Raises:
        FileNotFoundError: with instructions for regenerating the cache.
        ValueError: if the file is not a BIM context JSON document.
    """
    p = Path(path) if path is not None else DEFAULT_CONTEXT_PATH
    if not p.is_file():
        raise FileNotFoundError(
            f"BIM context cache not found: {p}. It is generated from the IFC model with "
            f"`python scripts/build_bim_context.py` (requires ifcopenshell and shapely) and "
            f"is normally committed as data/bim_context.json."
        )
    regen = "regenerate it with `python scripts/build_bim_context.py`"
    try:
        with open(p, encoding="utf-8") as fh:
            ctx = json.load(fh)
    except UnicodeDecodeError as exc:
        raise ValueError(f"{p} is not UTF-8 encoded JSON ({exc}); {regen}.") from exc
    except json.JSONDecodeError as exc:
        raise ValueError(f"{p} is not valid JSON ({exc}); {regen}.") from exc
    if not isinstance(ctx, dict) or "locations" not in ctx:
        raise ValueError(f"{p} does not look like a BIM context file (no 'locations' key); {regen}.")
    locs = ctx["locations"]
    if not isinstance(locs, dict) or not all(isinstance(v, dict) for v in locs.values()):
        raise ValueError(f"{p}: 'locations' must be an object mapping location ids to objects; {regen}.")
    if not isinstance(ctx.get("plan", {}), dict):
        raise ValueError(f"{p}: 'plan' must be an object; {regen}.")
    return ctx


def get_location_context(ctx: dict | None, location_id: str | None) -> dict | None:
    """Return the context entry of a registry location (case-insensitive, trimmed) or None."""
    if not ctx or not location_id:
        return None
    locs = ctx.get("locations") or {}
    key = str(location_id).strip()
    if key in locs:
        return locs[key]
    up = key.upper()
    for k, v in locs.items():
        if k.upper() == up:
            return v
    return None


def context_summary(ctx: dict | None, location_id: str | None) -> str:
    """One-line BIM context summary for a location ("" if unknown)."""
    loc = get_location_context(ctx, location_id)
    return str(loc.get("summary", "")) if loc else ""


@functools.lru_cache(maxsize=2)
def _open_ifc_cached(path: str, mtime: float):  # mtime only invalidates the cache
    import ifcopenshell

    return ifcopenshell.open(path)


def live_lookup(ifc_path: str | os.PathLike | None, global_id: str) -> dict:
    """Look up one element directly in the IFC file (used by the agent tool ``query_ifc_element``).

    Returns ``{"available": False, "reason": ...}`` when IfcOpenShell or the file is missing,
    ``{"available": True, "found": False, ...}`` for an unknown GlobalId, otherwise a plain
    JSON-serialisable dict with class, name, long name, storey, host and a subset of property
    / quantity sets.
    """
    if not ifcopenshell_available():
        return {"available": False, "reason": "ifcopenshell is not installed; use the cached BIM context"}
    path = Path(ifc_path) if ifc_path else DEFAULT_IFC_PATH
    if not path.is_file():
        return {"available": False, "reason": f"IFC file not found: {path}"}
    gid = str(global_id or "").strip()
    try:
        import ifcopenshell.util.element as ue

        model = _open_ifc_cached(str(path.resolve()), path.stat().st_mtime)
        try:
            el = model.by_guid(gid)
        except Exception:
            return {"available": True, "found": False, "global_id": gid,
                    "error": f"GlobalId {gid!r} not found in {path.name}"}
        storey = _storey_of(el)
        host = _host_of(el)
        psets = {}
        for pname, props in sorted(ue.get_psets(el).items()):
            if not (pname == "BaseQuantities" or pname.endswith("Common") or pname.startswith("Qto_")):
                continue
            psets[pname] = {k: _jsonable(v) for k, v in sorted(props.items()) if k != "id"}
        return {
            "available": True, "found": True, "source": path.name,
            "global_id": el.GlobalId, "ifc_class": el.is_a(),
            "name": el.Name or "", "long_name": getattr(el, "LongName", None) or "",
            "object_type": getattr(el, "ObjectType", None) or "",
            "revit_element_id": getattr(el, "Tag", None) or "",
            "storey": (storey.Name or "") if storey else "",
            "host": ({"global_id": host.GlobalId, "ifc_class": host.is_a(), "name": host.Name or ""}
                     if host else None),
            "psets": psets,
        }
    except Exception as exc:  # never raise into the agent loop
        return {"available": True, "found": False, "global_id": gid, "error": f"IFC lookup failed: {exc}"}


def _jsonable(v: Any) -> Any:
    if isinstance(v, float):
        return round(v, 4)
    if isinstance(v, (int, str, bool)) or v is None:
        return v
    return str(v)


# ----------------------------------------------------------------------------- IFC helpers
def _storey_of(el):
    """Walk up containment / aggregation (and opening -> host) until an IfcBuildingStorey."""
    import ifcopenshell.util.element as ue

    cur, seen = el, 0
    while cur is not None and seen < 12:
        if cur.is_a("IfcBuildingStorey"):
            return cur
        nxt = ue.get_container(cur) or ue.get_aggregate(cur)
        if nxt is None and cur.is_a("IfcOpeningElement") and cur.VoidsElements:
            nxt = cur.VoidsElements[0].RelatingBuildingElement
        cur, seen = nxt, seen + 1
    return None


def _host_of(el):
    if el.is_a("IfcOpeningElement") and el.VoidsElements:
        return el.VoidsElements[0].RelatingBuildingElement
    return None


def _quantities(el) -> dict:
    import ifcopenshell.util.element as ue

    try:
        return dict(ue.get_psets(el, qtos_only=True).get("BaseQuantities", {}))
    except Exception:
        return {}


def _revit_type_label(name: str | None) -> str:
    """'楼板:Generic 50mm:4817999:3' -> 'Generic 50mm' (Revit Family:Type:Id naming)."""
    s = (name or "").strip()
    parts = [p.strip() for p in s.split(":")]
    if len(parts) >= 2 and parts[1]:
        return parts[1]
    return s


def _read_registry(path: str | os.PathLike) -> List[dict]:
    for enc in ("utf-8-sig", "gbk"):
        try:
            with open(path, newline="", encoding=enc) as fh:
                rows = [{(k or "").strip(): (",".join(v) if isinstance(v, list) else (v or "")).strip()
                         for k, v in r.items()} for r in csv.DictReader(fh)]
            break
        except UnicodeDecodeError:
            continue
    else:
        raise ValueError(f"cannot decode registry {path}")
    need = {"location_id", "element_id", "element_type"}
    if rows and not need.issubset(rows[0].keys()):
        raise ValueError(f"registry {path} lacks columns {sorted(need - set(rows[0].keys()))}")
    rows = [r for r in rows if r.get("location_id")]
    seen: Dict[str, int] = {}
    for i, r in enumerate(rows, start=2):
        key = r["location_id"].upper()
        if key in seen:
            raise ValueError(f"registry {path}: duplicate location_id {r['location_id']!r} "
                             f"(rows {seen[key]} and {i})")
        seen[key] = i
    return rows


# ----------------------------------------------------------------------------- geometry helpers
def _clip_triangles_below(tris, zc: float):
    """Clip (n,3,3) triangles to z <= zc; return (tri_xy (k,3,2), quad_xy (m,4,2))."""
    import numpy as np

    below = tris[:, :, 2] <= zc
    nb = below.sum(axis=1)
    keep = tris[nb == 3][:, :, :2]
    extra_tris, quads = [], []
    for t, b in zip(tris[(nb == 1) | (nb == 2)], below[(nb == 1) | (nb == 2)]):
        pts = []
        for i in range(3):
            p, q = t[i], t[(i + 1) % 3]
            if b[i]:
                pts.append(p[:2])
            if b[i] != b[(i + 1) % 3]:
                s = (zc - p[2]) / (q[2] - p[2])
                pts.append((p + s * (q - p))[:2])
        (extra_tris if len(pts) == 3 else quads).append(pts)
    if extra_tris:
        keep = np.concatenate([keep, np.asarray(extra_tris)], axis=0)
    quad_arr = np.asarray(quads) if quads else np.zeros((0, 4, 2))
    return keep, quad_arr


def _footprint(verts, faces, offset_xy, zclip: float | None = None):
    """Union of the mesh triangles projected to XY (relative to offset), or None."""
    import numpy as np
    import shapely

    v = np.asarray(verts, dtype=float).reshape(-1, 3).copy()
    if v.size == 0:
        return None
    v[:, 0] -= offset_xy[0]
    v[:, 1] -= offset_xy[1]
    idx = np.asarray(faces, dtype=np.int64).reshape(-1, 3)
    tris = v[idx]
    if zclip is not None:
        tri_xy, quad_xy = _clip_triangles_below(tris, zclip)
    else:
        tri_xy, quad_xy = tris[:, :, :2], np.zeros((0, 4, 2))
    polys = []
    if len(tri_xy):
        a = tri_xy[:, 1] - tri_xy[:, 0]
        b = tri_xy[:, 2] - tri_xy[:, 0]
        area = 0.5 * np.abs(a[:, 0] * b[:, 1] - a[:, 1] * b[:, 0])
        tri_xy = tri_xy[area > 1e-8]
        if len(tri_xy):
            polys.append(shapely.polygons(tri_xy))
    if len(quad_xy):
        q = shapely.make_valid(shapely.polygons(quad_xy))
        polys.append(q[shapely.area(q) > 1e-8])
    if not polys:
        return None
    geoms = np.concatenate(polys)
    if len(geoms) == 0:
        return None
    u = shapely.union_all(geoms, grid_size=UNION_GRID_M)
    if u.is_empty:
        return None
    # close hairline cracks left between triangles
    u = u.buffer(0.002, join_style="mitre").buffer(-0.002, join_style="mitre")
    return None if u.is_empty else u


def _polys(geom) -> list:
    if geom is None or geom.is_empty:
        return []
    if geom.geom_type == "Polygon":
        return [geom]
    return [g for g in getattr(geom, "geoms", []) if g.geom_type == "Polygon" and not g.is_empty] + [
        p for g in getattr(geom, "geoms", []) if g.geom_type in ("MultiPolygon", "GeometryCollection")
        for p in _polys(g)]


def _ring(poly, tol: float = SIMPLIFY_TOL_M) -> list:
    s = poly.simplify(tol, preserve_topology=True)
    if s.is_empty or s.geom_type != "Polygon":
        s = poly
    coords = list(s.exterior.coords)[:-1]
    return [[round(x, COORD_DP), round(y, COORD_DP)] for x, y in coords]


def _largest_ring(geom, tol: float = SIMPLIFY_TOL_M) -> list:
    ps = _polys(geom)
    return _ring(max(ps, key=lambda p: p.area), tol) if ps else []


def _all_rings(geom, tol: float = SIMPLIFY_TOL_M, min_area: float = 1e-4) -> list:
    out = []
    for p in sorted(_polys(geom), key=lambda p: (-p.area, p.bounds)):
        if p.area >= min_area:
            r = _ring(p, tol)
            if len(r) >= 3:
                out.append(r)
    return out


def _r(v: float, dp: int = COORD_DP) -> float:
    return round(float(v), dp)


def _mrr_dims(geom) -> Tuple[float, float]:
    """(long, short) side lengths of the minimum rotated rectangle."""
    import shapely

    mrr = shapely.minimum_rotated_rectangle(geom)
    if mrr.geom_type != "Polygon":
        return 0.0, 0.0
    c = list(mrr.exterior.coords)
    a = math.dist(c[0], c[1])
    b = math.dist(c[1], c[2])
    return max(a, b), min(a, b)


def _sha256(path: Path) -> str:
    import hashlib

    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _ifc_header_timestamp(model) -> str:
    """FILE_NAME time stamp of the IFC header ("" if unavailable)."""
    try:
        return str(model.header.file_name.time_stamp or "")
    except Exception:
        return ""


def _true_north_deg(model) -> float:
    """Angle (degrees, counter-clockwise) from world +Y to true north (IfcGeometricRepresentationContext.TrueNorth)."""
    for c in model.by_type("IfcGeometricRepresentationContext"):
        tn = getattr(c, "TrueNorth", None)
        if tn is not None and tn.DirectionRatios and len(tn.DirectionRatios) >= 2:
            x, y = float(tn.DirectionRatios[0]), float(tn.DirectionRatios[1])
            return round(math.degrees(math.atan2(-x, y)), 3) + 0.0
    return 0.0


def _space_ref(sp: dict) -> dict:
    return {"global_id": sp["global_id"], "name": sp["name"], "long_name": sp["long_name"]}


def _room_label(sp: dict) -> str:
    ln, nm = sp.get("long_name") or "", sp.get("name") or ""
    if ln and nm and nm not in ln:
        return f"{ln} {nm}"
    return ln or nm or sp.get("global_id", "")


def _group_rooms(rooms: List[dict]) -> str:
    """'12 BEDROOM (A601-A612), TOILET A' style compact listing."""
    groups: Dict[str, List[str]] = {}
    for r in rooms:
        groups.setdefault(r.get("long_name") or "ROOM", []).append(r.get("name") or "")
    parts = []
    for ln in sorted(groups, key=lambda k: (-len(groups[k]), k)):
        names = sorted(n for n in groups[ln] if n)
        if len(names) == 1:
            parts.append(f"{ln} {names[0]}" if names[0] not in ln else ln)
        elif len(names) <= 3:
            parts.append(f"{len(names)} {ln} ({', '.join(names)})")
        else:
            parts.append(f"{len(names)} {ln} ({names[0]}-{names[-1]})")
    return ", ".join(parts)


# ----------------------------------------------------------------------------- builder
def build_bim_context(ifc_path: str | os.PathLike = DEFAULT_IFC_PATH,
                      registry_csv: str | os.PathLike = DEFAULT_REGISTRY_PATH,
                      storey: str = "6/F", *, require_storey: bool = True) -> dict:
    """Derive the BIM context (SPEC section 4) for the registry locations on one storey.

    Needs IfcOpenShell, numpy and shapely (imported lazily).  Only the elements of the
    requested storey (plus any registry element elsewhere) are tessellated.

    Args:
        require_storey: every registry element must belong to ``storey`` (spaces via
            aggregation, openings via their host slab).  IDS 1.0 cannot express this storey
            membership for IFC2X3 openings, so it is enforced here.

    Raises:
        ImportError: if IfcOpenShell / shapely are not installed.
        ValueError: if the storey or a registry GlobalId is not in the model, if a registry
            element is on another storey, or if the registry has duplicate location ids.
    """
    try:
        import ifcopenshell
        import ifcopenshell.geom
        import ifcopenshell.util.element as ue
        import ifcopenshell.util.unit as uu
        import numpy as np
        import shapely
    except ImportError as exc:  # pragma: no cover - exercised via monkeypatch in tests
        raise ImportError(
            "build_bim_context needs ifcopenshell, numpy and shapely "
            "(pip install ifcopenshell shapely); the runtime can use the cached "
            "data/bim_context.json instead."
        ) from exc

    ifc_path = Path(ifc_path)
    model = ifcopenshell.open(str(ifc_path))
    unit = uu.calculate_unit_scale(model)  # project length unit -> metres
    area_unit = uu.calculate_unit_scale(model, "AREAUNIT")  # project area unit -> square metres
    storeys = [s for s in model.by_type("IfcBuildingStorey") if s.Name == storey or s.LongName == storey]
    if not storeys:
        names = [s.Name for s in model.by_type("IfcBuildingStorey")]
        raise ValueError(f"Storey {storey!r} not found in {ifc_path.name}; storeys: {names}")
    st = storeys[0]
    elevation = _storey_elevation_m(st, unit)   # IfcBuildingStorey.Elevation (building-relative)
    world_z = _storey_world_z_m(st, unit)       # storey placement in world Z (used for cuts / cameras)
    below = _storey_below(model, st, unit)
    registry = _read_registry(registry_csv)

    # ---- collect elements on the storey (spaces are aggregated, openings reach it via the host)
    members = ue.get_decomposition(st)
    spaces = sorted((e for e in members if e.is_a("IfcSpace")), key=lambda e: (e.Name or "", e.GlobalId))
    walls = sorted((e for e in members if e.is_a() in PLAN_WALL_CLASSES), key=lambda e: e.GlobalId)
    doors = sorted((e for e in members if e.is_a("IfcDoor")), key=lambda e: e.GlobalId)
    flights = sorted((e for e in members if e.is_a("IfcStairFlight")), key=lambda e: e.GlobalId)
    landings = sorted((e for e in members if e.is_a("IfcSlab") and ue.get_aggregate(e) is not None
                       and ue.get_aggregate(e).is_a("IfcStair")), key=lambda e: e.GlobalId)
    slab_openings = sorted((e for e in members if e.is_a("IfcOpeningElement") and e.VoidsElements
                            and e.VoidsElements[0].RelatingBuildingElement.is_a("IfcSlab")),
                           key=lambda e: e.GlobalId)

    reg_elements: Dict[str, Any] = {}
    for row in registry:
        try:
            reg_elements[row["location_id"]] = model.by_guid(row["element_id"])
        except Exception as exc:
            raise ValueError(f"registry {row['location_id']}: GlobalId {row['element_id']} "
                             f"not found in {ifc_path.name}") from exc
        if require_storey:
            el_st = _storey_of(reg_elements[row["location_id"]])
            if el_st is None or el_st != st:
                raise ValueError(f"registry {row['location_id']}: {row['element_id']} is on storey "
                                 f"{(el_st.Name if el_st is not None else None)!r}, not {storey!r}")

    targets: Dict[int, Any] = {}
    for group in (spaces, walls, doors, flights, landings, slab_openings, list(reg_elements.values())):
        for e in group:
            targets[e.id()] = e

    # ---- tessellate (world coordinates, metres)
    settings = ifcopenshell.geom.settings()
    settings.set("use-world-coords", True)
    meshes: Dict[str, Tuple[Any, Any]] = {}
    it = ifcopenshell.geom.iterator(settings, model, 1, include=list(targets.values()))
    if it.initialize():
        while True:
            shp = it.get()
            g = shp.geometry
            meshes[shp.guid] = (np.asarray(g.verts, dtype=float).reshape(-1, 3), np.asarray(g.faces, dtype=np.int64))
            if not it.next():
                break

    plan_ids = {e.GlobalId for e in spaces + walls + doors + flights + landings}
    allv = [meshes[g][0] for g in plan_ids if g in meshes and len(meshes[g][0])]
    if not allv:
        raise ValueError(f"no geometry found on storey {storey!r}")
    allv = np.concatenate(allv)
    origin = [float(math.floor(allv[:, 0].min())), float(math.floor(allv[:, 1].min()))]
    ox, oy = origin
    cut_z = world_z + WALL_CUT_HEIGHT_M

    def fp(e, clip: float | None = None):
        m = meshes.get(e.GlobalId)
        if m is None:
            return None
        return _footprint(m[0], m[1], origin, clip)

    # ---- spaces
    space_info: Dict[str, dict] = {}
    for sp in spaces:
        geom = fp(sp)
        if geom is None:
            continue
        q = _quantities(sp)
        area = q.get("NetFloorArea") or q.get("GrossFloorArea")
        space_info[sp.GlobalId] = {
            "global_id": sp.GlobalId, "name": sp.Name or "", "long_name": sp.LongName or "",
            "geom": geom, "area_m2": round(float(area) * area_unit, 2) if area else round(geom.area, 2),
        }

    door_info: Dict[str, dict] = {}
    for d in doors:
        geom = fp(d)
        if geom is not None:
            door_info[d.GlobalId] = {"global_id": d.GlobalId, "name": d.Name or "", "geom": geom,
                                     "sides": _door_sides(geom, space_info)}

    stair_parts: Dict[str, dict] = {}  # stair-ish element gid -> {geom, stair (gid,name,cls)}
    for e in flights + landings:
        geom = fp(e)
        if geom is None:
            continue
        parent = ue.get_aggregate(e)
        owner = parent if parent is not None and parent.is_a("IfcStair") else e
        stair_parts[e.GlobalId] = {"geom": geom, "ifc_class": e.is_a(),
                                   "owner": {"global_id": owner.GlobalId, "name": owner.Name or "",
                                             "ifc_class": owner.is_a()}}
    stairs_union: Dict[str, dict] = {}
    for part in stair_parts.values():
        o = part["owner"]
        if part["ifc_class"] != "IfcStairFlight":
            continue  # distance is measured to the flights (landings are drawn only)
        s = stairs_union.setdefault(o["global_id"], {**o, "geoms": []})
        s["geoms"].append(part["geom"])
    for s in stairs_union.values():
        s["geom"] = shapely.union_all(s.pop("geoms"))

    # ---- registry locations
    locations: Dict[str, dict] = {}
    reg_rows = {r["location_id"]: r for r in registry}
    corridor_rooms: Dict[str, List[str]] = {}
    for loc_id in sorted(reg_elements, key=_loc_sort_key):
        el = reg_elements[loc_id]
        row = reg_rows[loc_id]
        geom = fp(el)
        el_storey = _storey_of(el)
        entry: Dict[str, Any] = {
            "location_id": loc_id, "global_id": el.GlobalId, "ifc_class": el.is_a(),
            "storey": (el_storey.Name or "") if el_storey else "",
            "registry_name": row.get("name", ""), "issue_type": row.get("issue_type", ""),
            "ifc_name": el.Name or "", "revit_element_id": getattr(el, "Tag", None) or "",
        }
        if el.GlobalId in meshes:
            v = meshes[el.GlobalId][0]
            lo, hi = v.min(axis=0), v.max(axis=0)
            c = (lo + hi) / 2.0
            if geom is not None:
                cpt = geom.centroid
                c[0], c[1] = cpt.x + ox, cpt.y + oy
            entry["centroid"] = [_r(c[0] - ox), _r(c[1] - oy), _r(c[2])]
            entry["bbox_min"] = [_r(lo[0] - ox), _r(lo[1] - oy), _r(lo[2])]
            entry["bbox_max"] = [_r(hi[0] - ox), _r(hi[1] - oy), _r(hi[2])]
        else:
            entry["centroid"] = entry["bbox_min"] = entry["bbox_max"] = None
        entry["footprint"] = _largest_ring(geom, 0.005) if geom is not None else []

        if el.is_a("IfcOpeningElement"):
            _describe_opening(entry, el, geom, space_info, unit)
            # fall height through the opening = this storey's elevation - next storey below
            own = el_storey if el_storey is not None else st
            own_below = below if own == st else _storey_below(model, own, unit)
            if own_below is not None:
                entry["storey_below"] = own_below.Name or ""
                entry["fall_height_m"] = _r(_storey_elevation_m(own, unit) - _storey_elevation_m(own_below, unit), 2)
            else:
                entry["storey_below"] = ""
                entry["fall_height_m"] = None
        elif el.is_a("IfcSpace"):
            _describe_corridor(entry, el, geom, space_info, door_info, stairs_union)
            for rm in entry.get("rooms_served", []):
                corridor_rooms.setdefault(rm["global_id"], []).append(loc_id)
        locations[loc_id] = entry

    # cross-links for the room containing each opening: spaces on the other side of its doors,
    # and the registry corridors that list the room as served
    corridor_by_gid = {locations[c]["global_id"]: c for c in locations if locations[c]["ifc_class"] == "IfcSpace"}
    for loc_id, entry in locations.items():
        if entry["ifc_class"] != "IfcOpeningElement":
            continue
        cs = entry.get("containing_space")
        via = sorted(corridor_rooms.get(cs["global_id"], []), key=_loc_sort_key) if cs else []
        entry["accessed_from"] = [{"location_id": c, "long_name": locations[c].get("long_name", "")}
                                  for c in via]
        entered: List[str] = []
        if cs:
            for d in sorted(door_info.values(), key=lambda d: d["global_id"]):
                if cs["global_id"] in d["sides"]:
                    entered += [g for g in d["sides"] if g != cs["global_id"] and g not in entered]
        entry["room_entered_from"] = sorted(
            ({**_space_ref(space_info[g]), "location_id": corridor_by_gid.get(g)} for g in entered),
            key=lambda s: (s["location_id"] is None, s["name"], s["global_id"]))
        entry["summary"] = _opening_summary(entry, storey)
    for loc_id, entry in locations.items():
        if entry["ifc_class"] == "IfcSpace":
            entry["summary"] = _corridor_summary(entry, storey)

    # ---- plan geometry
    reg_open_ids = {el.GlobalId: lid for lid, el in reg_elements.items() if el.is_a("IfcOpeningElement")}
    plan_spaces = [{"global_id": s["global_id"], "name": s["name"], "long_name": s["long_name"],
                    "polygon": _largest_ring(s["geom"])}
                   for s in sorted(space_info.values(), key=lambda s: (s["name"], s["global_id"]))]
    plan_walls = []
    for w in walls:
        geom = fp(w, cut_z)
        above = geom is None
        if above:  # wall entirely above the cut plane (e.g. high-level glazing): full projection
            geom = fp(w)
        rings = _all_rings(geom) if geom is not None else []
        if rings:
            item = {"global_id": w.GlobalId, "polygons": rings}
            if above:
                item["above_cut"] = True
            plan_walls.append(item)
    plan_doors = [{"global_id": g, "polygon": _largest_ring(d["geom"])}
                  for g, d in sorted(door_info.items())]
    plan_stairs = [{"global_id": g, "ifc_class": p["ifc_class"], "stair_global_id": p["owner"]["global_id"],
                    "polygon": _largest_ring(p["geom"])}
                   for g, p in sorted(stair_parts.items())]
    plan_openings = []
    for o in slab_openings + [e for e in reg_elements.values()
                              if e.is_a("IfcOpeningElement") and e not in slab_openings]:
        geom = fp(o)
        if geom is None:
            continue
        lid = reg_open_ids.get(o.GlobalId)
        if lid is None and _mrr_dims(geom)[1] <= MIN_PLAN_OPENING_M:
            continue
        plan_openings.append({"location_id": lid, "global_id": o.GlobalId, "polygon": _largest_ring(geom, 0.005)})
    plan_openings.sort(key=lambda o: (o["location_id"] is None, o["location_id"] or "", o["global_id"]))

    xs = [p[0] for coll in (plan_spaces, plan_doors, plan_stairs) for e in coll for p in e["polygon"]]
    ys = [p[1] for coll in (plan_spaces, plan_doors, plan_stairs) for e in coll for p in e["polygon"]]
    for w in plan_walls:
        for ring in w["polygons"]:
            xs += [p[0] for p in ring]
            ys += [p[1] for p in ring]
    bounds = [_r(min(xs)), _r(min(ys)), _r(max(xs)), _r(max(ys))]

    return {
        "schema_version": SCHEMA_VERSION,
        "source_ifc": ifc_path.name,
        "ifc_schema": model.schema,
        "storey": st.Name,
        "storey_global_id": st.GlobalId,
        "project_global_id": model.by_type("IfcProject")[0].GlobalId if model.by_type("IfcProject") else "",
        "source_ifc_timestamp": _ifc_header_timestamp(model),
        "source_ifc_sha256": _sha256(ifc_path),
        "storey_elevation_m": _r(elevation),
        "storey_world_z_m": _r(world_z),
        "generated_at": _dt.datetime.now(_dt.timezone.utc).replace(microsecond=0).isoformat(),
        "generator": GENERATOR,
        "origin": origin,
        "units": {"xy": "m, relative to origin", "z": "m, world", "size_mm": "mm"},
        "method": {
            "adjacency_tolerance_m": ADJACENCY_TOL_M, "simplify_tolerance_m": SIMPLIFY_TOL_M,
            "wall_cut_height_m": WALL_CUT_HEIGHT_M, "min_plan_opening_m": MIN_PLAN_OPENING_M,
            "stair_distance": "straight-line, corridor footprint to IfcStairFlight footprint",
        },
        "locations": locations,
        "plan": {
            "true_north_deg": _true_north_deg(model),
            "spaces": plan_spaces, "walls": plan_walls, "doors": plan_doors,
            "stairs": plan_stairs, "openings": plan_openings, "bounds": bounds,
        },
    }


def _storey_elevation_m(storey, unit: float) -> float:
    """Storey elevation in metres (IfcBuildingStorey.Elevation, falling back to the placement Z)."""
    if storey.Elevation is not None:
        return float(storey.Elevation) * unit
    try:
        import ifcopenshell.util.placement as up

        return float(up.get_local_placement(storey.ObjectPlacement)[2][3]) * unit
    except Exception:
        return 0.0


def _storey_world_z_m(storey, unit: float) -> float:
    """World Z (metres) of the storey's object placement; falls back to Elevation."""
    try:
        import ifcopenshell.util.placement as up

        if storey.ObjectPlacement is not None:
            return float(up.get_local_placement(storey.ObjectPlacement)[2][3]) * unit
    except Exception:
        pass
    return _storey_elevation_m(storey, unit)


def _storey_below(model, storey, unit: float):
    """The IfcBuildingStorey with the highest elevation strictly below ``storey`` (or None)."""
    z = _storey_elevation_m(storey, unit)
    lower = [s for s in model.by_type("IfcBuildingStorey")
             if s != storey and _storey_elevation_m(s, unit) < z - 1e-6]
    return max(lower, key=lambda s: _storey_elevation_m(s, unit)) if lower else None


def _loc_sort_key(loc_id: str):
    head = loc_id.rstrip("0123456789")
    tail = loc_id[len(head):]
    return (head, int(tail) if tail.isdigit() else 0, loc_id)


def _describe_opening(entry: dict, el, geom, space_info: dict, unit: float) -> None:
    from shapely.geometry import Point

    host = _host_of(el)
    entry["host"] = ({"global_id": host.GlobalId, "ifc_class": host.is_a(), "name": host.Name or "",
                      "type": _revit_type_label(getattr(host, "ObjectType", None) or host.Name)}
                     if host else None)
    q = _quantities(el)
    w, h, d = q.get("Width"), q.get("Height"), q.get("Depth")
    if w and h:
        entry["size_mm"] = {"x": int(round(float(w) * unit * 1000)), "y": int(round(float(h) * unit * 1000))}
        entry["size_source"] = "BaseQuantities Width x Height"
    elif geom is not None:
        a, b = _mrr_dims(geom)
        entry["size_mm"] = {"x": int(round(a * 1000)), "y": int(round(b * 1000))}
        entry["size_source"] = "footprint (minimum rotated rectangle)"
    else:
        entry["size_mm"] = None
        entry["size_source"] = ""
    entry["depth_mm"] = int(round(float(d) * unit * 1000)) if d else None
    entry["containing_space"] = None
    entry["nearest_space"] = None
    if geom is None:
        return
    pt = Point(geom.centroid.x, geom.centroid.y)
    inside = [s for s in space_info.values() if s["geom"].contains(pt)]
    if inside:
        best = min(inside, key=lambda s: s["geom"].area)
        entry["containing_space"] = _space_ref(best)
    elif space_info:
        best = min(space_info.values(), key=lambda s: s["geom"].distance(pt))
        entry["nearest_space"] = {**_space_ref(best), "distance_m": _r(best["geom"].distance(pt), 2)}


def _door_sides(door_geom, space_info: dict) -> List[str]:
    """GlobalIds of the spaces on the two faces of a door (probe points beyond the wall).

    The door footprint's minimum rotated rectangle gives the leaf direction (long side) and
    the wall normal (short side).  Points 0.25 m and 0.5 m beyond each face are tested
    against the space footprints (smallest containing space wins).
    """
    import shapely
    from shapely.geometry import Point

    mrr = shapely.minimum_rotated_rectangle(door_geom)
    if mrr.geom_type != "Polygon":
        return []
    c = list(mrr.exterior.coords)
    e1 = (c[1][0] - c[0][0], c[1][1] - c[0][1])
    e2 = (c[2][0] - c[1][0], c[2][1] - c[1][1])
    l1, l2 = math.hypot(*e1), math.hypot(*e2)
    if min(l1, l2) < 1e-6:
        return []
    short, t = (e1, l1) if l1 < l2 else (e2, l2)
    nx, ny = short[0] / t, short[1] / t
    cx, cy = mrr.centroid.x, mrr.centroid.y
    sides: List[str] = []
    for sign in (1.0, -1.0):
        for off in (t / 2 + 0.25, t / 2 + 0.5):
            pt = Point(cx + sign * nx * off, cy + sign * ny * off)
            hits = [s for s in space_info.values() if s["geom"].contains(pt)]
            if hits:
                g = min(hits, key=lambda s: s["geom"].area)["global_id"]
                if g not in sides:
                    sides.append(g)
                break
    return sides


def _describe_corridor(entry: dict, el, geom, space_info: dict, door_info: dict, stairs_union: dict) -> None:
    me = space_info.get(el.GlobalId)
    entry["name"] = el.Name or ""
    entry["long_name"] = getattr(el, "LongName", None) or ""
    entry["area_m2"] = me["area_m2"] if me else (round(geom.area, 2) if geom is not None else None)
    entry["area_source"] = "BaseQuantities NetFloorArea" if me and _quantities(el).get("NetFloorArea") else "footprint"
    entry["footprint_area_m2"] = round(geom.area, 2) if geom is not None else None
    entry["adjacent_spaces"], entry["doors"], entry["rooms_served"] = [], [], []
    entry["nearest_stair"] = None
    if geom is None:
        return
    grown = geom.buffer(ADJACENCY_TOL_M)
    adj = [s for g, s in space_info.items() if g != el.GlobalId and s["geom"].distance(geom) <= ADJACENCY_TOL_M]
    adj.sort(key=lambda s: (s["name"], s["global_id"]))
    drs = [d for d in door_info.values() if d["geom"].intersects(grown)]
    drs.sort(key=lambda d: d["global_id"])
    served = []
    door_entries = []
    for d in drs:
        sides = d.get("sides", [])
        other = [g for g in sides if g != el.GlobalId]
        opens_here = el.GlobalId in sides
        door_entries.append({"global_id": d["global_id"], "name": d["name"], "opens_onto_corridor": opens_here,
                             "leads_to": _space_ref(space_info[other[0]]) if opens_here and other else None})
    for s in adj:
        # SPEC rule: an adjacent space touching (0.4 m) one of the corridor's doors ...
        touching = [d for d in drs if d["geom"].buffer(ADJACENCY_TOL_M).intersects(s["geom"])]
        # ... refined: the door must actually connect the corridor and that space (door-side probes),
        # which removes rooms that merely touch a door near a corner.
        if any(el.GlobalId in d.get("sides", []) and s["global_id"] in d.get("sides", []) for d in touching):
            served.append(s)
    entry["adjacent_spaces"] = [_space_ref(s) for s in adj]
    entry["doors"] = door_entries
    entry["doors_opening_onto_corridor"] = sum(1 for d in door_entries if d["opens_onto_corridor"])
    entry["rooms_served"] = [_space_ref(s) for s in served]
    entry["rooms_served_spec_rule"] = [
        _space_ref(s) for s in adj
        if any(d["geom"].buffer(ADJACENCY_TOL_M).intersects(s["geom"]) for d in drs)]
    if stairs_union:
        best = min(stairs_union.values(), key=lambda s: s["geom"].distance(geom))
        entry["nearest_stair"] = {"global_id": best["global_id"], "name": best["name"],
                                  "ifc_class": best["ifc_class"], "distance_m": _r(best["geom"].distance(geom), 1)}


def _opening_summary(e: dict, storey: str) -> str:
    size = e.get("size_mm")
    size_txt = f"{size['x']} x {size['y']} mm" if size else "Unsized"
    cs = e.get("containing_space")
    if cs:
        where = f"in {_room_label(cs)}"
    elif e.get("nearest_space"):
        ns = e["nearest_space"]
        where = f"{ns['distance_m']} m from {_room_label(ns)} (not inside any IfcSpace)"
    else:
        where = "(no containing IfcSpace)"
    host = e.get("host")
    host_txt = f" (host slab: {host['type']}" if host else " (no host slab"
    if host and e.get("depth_mm"):
        host_txt += f", {e['depth_mm']} mm thick"
    host_txt += ")"
    txt = f"{size_txt} slab opening {where}{host_txt}, {e.get('storey') or storey}"
    fh = e.get("fall_height_m")
    if fh is not None and e.get("storey_below"):
        cmp = ">=" if fh >= FALL_HEIGHT_THRESHOLD_M else "<"
        txt += (f"; fall height to {e['storey_below']} approx. {fh:.1f} m "
                f"({cmp} {FALL_HEIGHT_THRESHOLD_M:g} m threshold of Cap. 59I r.38B)")
    via = e.get("accessed_from") or []
    entered = e.get("room_entered_from") or []
    if via:
        txt += "; room opens onto " + ", ".join(f"{v['long_name']} ({v['location_id']})" for v in via)
    elif entered:
        txt += "; room entered from " + ", ".join(_room_label(s) for s in entered[:3])
        if len(entered) > 3:
            txt += f" and {len(entered) - 3} more"
    return txt


def _corridor_summary(e: dict, storey: str) -> str:
    rooms = e.get("rooms_served") or []
    area = e.get("area_m2")
    head = f"Corridor {e.get('long_name') or e.get('name')} ({e.get('name')}, {area:.1f} m2, {e.get('storey') or storey})" \
        if area is not None else f"Corridor {e.get('long_name') or e.get('name')}"
    txt = f"{head} giving access to {len(rooms)} room{'s' if len(rooms) != 1 else ''}"
    if rooms:
        txt += f" ({_group_rooms(rooms)})"
    n_doors = e.get("doors_opening_onto_corridor", len(e.get("doors") or []))
    txt += f"; {n_doors} doors open onto it"
    ns = e.get("nearest_stair")
    txt += f"; nearest stair {ns['distance_m']:.1f} m (straight line)" if ns else "; no stair on this storey"
    return txt


# ----------------------------------------------------------------------------- JSON writer
def _is_numeric_tree(o: Any) -> bool:
    if isinstance(o, (int, float)) and not isinstance(o, bool):
        return True
    if isinstance(o, list):
        return all(_is_numeric_tree(x) for x in o)
    return False


def _has_nested_dict(o: Any) -> bool:
    if isinstance(o, dict):
        return any(isinstance(v, (dict, list)) and (isinstance(v, dict) or any(isinstance(x, dict) for x in v))
                   for v in o.values())
    return False


def dumps_context(ctx: dict) -> str:
    """Serialise the context compactly but diff-friendly (one plan entity per line)."""
    def enc(o: Any, level: int) -> str:
        pad, pad1 = " " * level, " " * (level + 1)
        compact = json.dumps(o, ensure_ascii=False, separators=(",", ":"))
        if not isinstance(o, (dict, list)) or _is_numeric_tree(o):
            return compact
        if isinstance(o, dict):
            if not _has_nested_dict(o) and len(compact) < 4000:
                return compact
            items = [f"{pad1}{json.dumps(k, ensure_ascii=False)}: {enc(v, level + 1)}" for k, v in o.items()]
            return "{\n" + ",\n".join(items) + "\n" + pad + "}"
        if not o or all(not isinstance(x, (dict, list)) for x in o):
            return compact
        return "[\n" + ",\n".join(pad1 + enc(x, level + 1) for x in o) + "\n" + pad + "]"

    return enc(ctx, 0) + "\n"


def write_bim_context(ctx: dict, path: str | os.PathLike = DEFAULT_CONTEXT_PATH) -> Path:
    """Write the context JSON (UTF-8) and return the path.

    Deterministic: when the file already exists and only ``generated_at`` would change, the
    previous ``generated_at`` is kept, so rebuilding an unchanged model rewrites identical bytes.
    """
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    out = dict(ctx)
    if p.is_file():
        try:
            old = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            old = None
        if isinstance(old, dict) and "generated_at" in old:
            strip = lambda d: {k: v for k, v in d.items() if k != "generated_at"}  # noqa: E731
            if json.loads(dumps_context(strip(out))) == strip(old):
                out["generated_at"] = old["generated_at"]
    p.write_text(dumps_context(out), encoding="utf-8")
    return p


__all__ = [
    "DEFAULT_CONTEXT_PATH", "DEFAULT_IFC_PATH", "DEFAULT_REGISTRY_PATH",
    "ifcopenshell_available", "load_bim_context", "get_location_context", "context_summary",
    "build_bim_context", "live_lookup", "write_bim_context", "dumps_context",
]
