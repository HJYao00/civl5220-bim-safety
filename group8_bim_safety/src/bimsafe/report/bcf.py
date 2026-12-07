"""BCF 2.1 export of inspection findings (SPEC section 4).

Each non-Safe current finding becomes one BCF topic so that the issue can be opened in any
BIM viewer (Solibri, BIMcollab, Revit/Navisworks plug-ins, BlenderBIM ...) directly at the
IFC element it refers to:

    bcf.version                      VersionId 2.1
    project.bcfp                     project name / IfcProject GlobalId
    <topic-guid>/markup.bcf          Topic (title, type, status, priority, labels, description) + Comment
    <topic-guid>/viewpoint.bcfv      selected IfcGuid, colouring, plan clipping plane, perspective camera
    <topic-guid>/snapshot.png        plan crop around the element (bimsafe.plan_view)

The camera is placed above the element centroid in **world** coordinates (the cached context
stores XY relative to ``origin``; the origin is added back), looks straight down
(direction 0,0,-1, up 0,1,0) with a 60 degree field of view.  A clipping plane at the plan cut
height (storey + 1.2 m) hides the floors above, so the viewer opens on a plan of 6/F.

The exporter never downgrades a status: only a finding whose status is exactly "Safe" is
treated as safe; any unrecognised status ("HAZARDOUS", "", None ...) is exported as
"Verification Required" with a logged warning (fail-safe asymmetry).  Naive timestamps are
Hong Kong local time and are written with a +08:00 offset.
"""
from __future__ import annotations

import datetime as _dt
import logging
import math
import random
import re
import uuid
import zipfile
from pathlib import Path
from typing import Iterable, List, Optional, Sequence
from xml.sax.saxutils import escape

log = logging.getLogger(__name__)

STATUS_SAFE = "Safe"
STATUS_HAZARD = "Hazard"
STATUS_VERIFY = "Verification Required"

TOPIC_TYPES = {STATUS_HAZARD: "Issue", STATUS_VERIFY: "Request for Verification", STATUS_SAFE: "Information"}
STATUS_HEX = {STATUS_SAFE: "2E7D32", STATUS_HAZARD: "C62828", STATUS_VERIFY: "F9A825"}
SEVERITY = {STATUS_HAZARD: 0, STATUS_VERIFY: 1, STATUS_SAFE: 2}

IFC_GUID_RE = re.compile(r"^[0-9A-Za-z_$]{22}$")
_XML_ILLEGAL = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f￾￿\ud800-\udfff]")

CUT_HEIGHT_M = 1.2          # section plane above the storey elevation (same as the plan view)
FIELD_OF_VIEW = 60.0
MIN_CAMERA_HEIGHT_M = 6.0
SNAPSHOT_SIZE_M = 14.0
DEFAULT_PROJECT_NAME = "CIVL5220 Group 8 — HKUST GGT 6/F"
HONG_KONG_TZ = _dt.timezone(_dt.timedelta(hours=8), "HKT")  # project timestamps are naive HK local time


# ----------------------------------------------------------------------------- small helpers
def _x(value) -> str:
    """XML-escape text and drop characters that XML 1.0 forbids (e.g. from mis-decoded names)."""
    return escape(_XML_ILLEGAL.sub("", "" if value is None else str(value)))


def _attr(value) -> str:
    return escape(_XML_ILLEGAL.sub("", str(value)), {'"': "&quot;"})


def _num(v: float) -> str:
    return f"{float(v):.4f}".rstrip("0").rstrip(".") if math.isfinite(float(v)) else "0"


def _iso(dt: _dt.datetime, tz: _dt.tzinfo = HONG_KONG_TZ) -> str:
    """xs:dateTime text; a naive datetime is interpreted as local time in ``tz``."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz)
    return dt.replace(microsecond=0).isoformat()


def _make_guid_factory(rng: Optional[random.Random]):
    if rng is None:
        return lambda: str(uuid.uuid4())
    return lambda: str(uuid.UUID(int=rng.getrandbits(128), version=4))


def _status_info(s) -> tuple:
    """(status for the topic, recognised?) - only an exact "Safe" is safe (fail-safe)."""
    t = "" if s is None else str(s).strip()
    if t == STATUS_SAFE:
        return STATUS_SAFE, True
    if t.lower() == STATUS_HAZARD.lower():
        return STATUS_HAZARD, True
    if t.lower() == STATUS_VERIFY.lower():
        return STATUS_VERIFY, True
    return STATUS_VERIFY, False


def _normalize_status(s) -> str:
    return _status_info(s)[0]


def _is_current(f: dict) -> bool:
    v = f.get("is_current", True)
    if isinstance(v, str):
        return v.strip().lower() not in {"false", "0", "no", ""}
    return bool(v)


def _location_entry(ctx: Optional[dict], location_id: str) -> Optional[dict]:
    if not ctx or not location_id:
        return None
    locs = ctx.get("locations") or {}
    key = str(location_id).strip().upper()
    return next((v for k, v in locs.items() if k.upper() == key), None)


def select_findings(findings: Iterable[dict], include_safe: bool = False,
                    include_superseded: bool = False) -> List[dict]:
    """Findings that become topics, in deterministic order (Hazard, Verify, Safe; then ids).

    Every finding whose status is not exactly "Safe" gets a topic; unrecognised statuses are
    logged and exported as Verification Required.
    """
    out = []
    for f in findings:
        if not (include_superseded or _is_current(f)):
            continue
        status, known = _status_info(f.get("status"))
        if not known:
            log.warning("BCF export: finding %s has unrecognised status %r; exported as %r",
                        f.get("inspection_id"), f.get("status"), STATUS_VERIFY)
        if status != STATUS_SAFE or include_safe:
            out.append(f)
    return sorted(out, key=lambda f: (SEVERITY.get(_normalize_status(f.get("status")), 9),
                                      str(f.get("location_id") or ""), str(f.get("inspection_id") or "")))


# ----------------------------------------------------------------------------- XML builders
def _version_xml() -> str:
    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            '<Version VersionId="2.1">\n  <DetailedVersion>2.1</DetailedVersion>\n</Version>\n')


def _project_xml(project_id: str, name: str) -> str:
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<ProjectExtension>\n'
            f'  <Project ProjectId="{_attr(project_id)}">\n    <Name>{_x(name)}</Name>\n  </Project>\n'
            '  <ExtensionSchema></ExtensionSchema>\n</ProjectExtension>\n')


def _description(f: dict, loc: Optional[dict]) -> str:
    status, known = _status_info(f.get("status"))
    status_txt = (f"Status: {status} (priority {f.get('priority') or '-'}; reason {f.get('reason_code') or '-'}; "
                  f"decided by deterministic rules)")
    if not known:
        status_txt = (f"Status: {status} - the record carried the unrecognised status {f.get('status')!r}, "
                      f"so it is treated as needing verification (fail-safe)")
    lines = [
        f"Finding: {f.get('finding') or '(no finding text)'}",
        f"Suggested action: {f.get('suggested_action') or '-'}",
        status_txt,
        f"Checklist: {f.get('checklist_id') or '-'}"
        + (f" - {f.get('checklist_ref')}" if f.get("checklist_ref") else ""),
        f"Inspection record: {f.get('inspection_id') or '-'} at {f.get('timestamp') or '-'}"
        + (f"; observed: \"{f.get('observed_condition')}\"" if f.get("observed_condition") else ""),
        f"Location: {f.get('location_id') or '-'} {f.get('location_name') or ''}".rstrip()
        + (f" - {f.get('element_type') or (loc or {}).get('ifc_class', '')} {f.get('element_id')}"
           if f.get("element_id") else " - no IFC element (location not resolved)"),
    ]
    bim = f.get("bim_context") or (loc or {}).get("summary")
    if bim:
        lines.append(f"BIM context: {bim}")
    lines.append("Generated by bimsafe; a human inspector must review this topic before closing it.")
    return "\n".join(lines)


def _markup_xml(f: dict, loc: Optional[dict], topic_guid: str, vp_guid: str, comment_guid: str, index: int,
                created: str, author: str, ifc_filename: str, ctx: Optional[dict], has_snapshot: bool) -> str:
    status = _normalize_status(f.get("status"))
    name = f.get("location_name") or f.get("location_id") or "Unknown location"
    title = f"{status}: {name} ({f.get('inspection_id') or '-'})"
    labels = [lab for lab in (f.get("issue_type"), f.get("checklist_id")) if lab]
    ctx = ctx or {}
    file_attrs = []
    pg = ctx.get("project_global_id")
    if pg and IFC_GUID_RE.match(pg):
        file_attrs.append(f'IfcProject="{_attr(pg)}"')
    sg = ctx.get("storey_global_id")
    if sg and IFC_GUID_RE.match(sg):
        file_attrs.append(f'IfcSpatialStructureElement="{_attr(sg)}"')
    file_attrs.append('isExternal="true"')
    out = ['<?xml version="1.0" encoding="UTF-8"?>', "<Markup>", "  <Header>",
           f"    <File {' '.join(file_attrs)}>", f"      <Filename>{_x(ifc_filename)}</Filename>"]
    ts = ctx.get("source_ifc_timestamp")
    if ts and re.match(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}", str(ts)):
        out.append(f"      <Date>{_x(ts)}</Date>")
    out += ["    </File>", "  </Header>",
            f'  <Topic Guid="{topic_guid}" TopicType="{_attr(TOPIC_TYPES.get(status, "Issue"))}" '
            f'TopicStatus="{"Closed" if status == STATUS_SAFE else "Open"}">',
            f"    <Title>{_x(title)}</Title>"]
    if f.get("priority"):
        out.append(f"    <Priority>{_x(f.get('priority'))}</Priority>")
    out.append(f"    <Index>{index}</Index>")
    out += [f"    <Labels>{_x(lab)}</Labels>" for lab in labels]
    out += [f"    <CreationDate>{created}</CreationDate>", f"    <CreationAuthor>{_x(author)}</CreationAuthor>",
            f"    <Description>{_x(_description(f, loc))}</Description>", "  </Topic>",
            f'  <Comment Guid="{comment_guid}">', f"    <Date>{created}</Date>",
            f"    <Author>{_x(author)}</Author>",
            f"    <Comment>{_x('Action required: ' + (f.get('suggested_action') or 'review on site'))}</Comment>",
            f'    <Viewpoint Guid="{vp_guid}"/>', "  </Comment>",
            f'  <Viewpoints Guid="{vp_guid}">', "    <Viewpoint>viewpoint.bcfv</Viewpoint>"]
    if has_snapshot:
        out.append("    <Snapshot>snapshot.png</Snapshot>")
    out += ["    <Index>0</Index>", "  </Viewpoints>", "</Markup>", ""]
    return "\n".join(out)


def camera_for(ctx: Optional[dict], loc: Optional[dict]) -> Optional[dict]:
    """World-coordinate camera above a location (or above the whole storey when loc is None)."""
    if not ctx:
        return None
    ox, oy = (ctx.get("origin") or [0.0, 0.0])[:2]
    # world Z of the storey placement (IfcBuildingStorey.Elevation is building-relative)
    elev = float(ctx.get("storey_world_z_m", ctx.get("storey_elevation_m")) or 0.0)
    if loc and loc.get("centroid"):
        cx, cy, cz = (list(loc["centroid"]) + [elev])[:3]
        lo, hi = loc.get("bbox_min") or loc["centroid"], loc.get("bbox_max") or loc["centroid"]
        span = max(float(hi[0]) - float(lo[0]), float(hi[1]) - float(lo[1]), 0.0)
    else:
        b = (ctx.get("plan") or {}).get("bounds")
        if not b:
            return None
        cx, cy, cz = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2, elev
        span = max(b[2] - b[0], b[3] - b[1])
    # height so that the view (60 deg FOV) shows the element plus ~3 m around it
    half_view = span / 2 + 3.0
    height = max(MIN_CAMERA_HEIGHT_M, half_view / math.tan(math.radians(FIELD_OF_VIEW / 2)))
    return {"x": float(cx) + float(ox), "y": float(cy) + float(oy), "z": float(cz) + height,
            "cut_z": elev + CUT_HEIGHT_M}


def _visinfo_xml(vp_guid: str, f: dict, loc: Optional[dict], cam: Optional[dict]) -> str:
    status = _normalize_status(f.get("status"))
    gid = str(f.get("element_id") or "").strip()
    cls = str(f.get("element_type") or (loc or {}).get("ifc_class") or "")
    out = ['<?xml version="1.0" encoding="UTF-8"?>', f'<VisualizationInfo Guid="{vp_guid}">', "  <Components>",
           f'    <ViewSetupHints SpacesVisible="{"true" if cls == "IfcSpace" else "false"}" '
           f'SpaceBoundariesVisible="false" OpeningsVisible="{"true" if cls == "IfcOpeningElement" else "false"}"/>']
    valid = bool(IFC_GUID_RE.match(gid))
    if valid:
        comp = [f'      <Component IfcGuid="{gid}">', "        <OriginatingSystem>bimsafe</OriginatingSystem>"]
        rid = (loc or {}).get("revit_element_id")
        if rid:
            comp.append(f"        <AuthoringToolId>{_x(rid)}</AuthoringToolId>")
        comp.append("      </Component>")
        out += ["    <Selection>"] + comp + ["    </Selection>"]
    out.append('    <Visibility DefaultVisibility="true"/>')
    if valid and status in STATUS_HEX:
        out += ["    <Coloring>", f'      <Color Color="{STATUS_HEX[status]}">',
                f'        <Component IfcGuid="{gid}"/>', "      </Color>", "    </Coloring>"]
    out.append("  </Components>")
    if cam:
        out += ["  <PerspectiveCamera>",
                f"    <CameraViewPoint><X>{_num(cam['x'])}</X><Y>{_num(cam['y'])}</Y><Z>{_num(cam['z'])}</Z>"
                "</CameraViewPoint>",
                "    <CameraDirection><X>0</X><Y>0</Y><Z>-1</Z></CameraDirection>",
                "    <CameraUpVector><X>0</X><Y>1</Y><Z>0</Z></CameraUpVector>",
                f"    <FieldOfView>{_num(FIELD_OF_VIEW)}</FieldOfView>", "  </PerspectiveCamera>",
                "  <ClippingPlanes>", "    <ClippingPlane>",
                f"      <Location><X>{_num(cam['x'])}</X><Y>{_num(cam['y'])}</Y><Z>{_num(cam['cut_z'])}</Z></Location>",
                "      <Direction><X>0</X><Y>0</Y><Z>1</Z></Direction>",
                "    </ClippingPlane>", "  </ClippingPlanes>"]
    out += ["</VisualizationInfo>", ""]
    return "\n".join(out)


def _snapshot_png(ctx: Optional[dict], f: dict, statuses: dict) -> Optional[bytes]:
    if not ctx:
        return None
    try:
        from bimsafe.plan_view import crop_png_bytes
    except Exception:  # matplotlib missing: the topic stays valid without a snapshot
        log.warning("BCF export: plan_view unavailable, topics are written without snapshot.png", exc_info=True)
        return None
    lid = str(f.get("location_id") or "").strip()
    loc = _location_entry(ctx, lid)
    status = _normalize_status(f.get("status"))
    title = (f"{lid} – {status} ({f.get('inspection_id') or '-'})" if loc
             else f"{status}: location '{lid or '?'}' not in registry ({f.get('inspection_id') or '-'})")
    size = SNAPSHOT_SIZE_M
    if loc and loc.get("bbox_min") and loc.get("bbox_max"):
        size = max(size, max(loc["bbox_max"][0] - loc["bbox_min"][0], loc["bbox_max"][1] - loc["bbox_min"][1]) + 4)
    try:
        return crop_png_bytes(ctx, location_id=(lid.upper() if loc else None), statuses=statuses,
                              size_m=size, dpi=150, title=title)
    except Exception:
        log.warning("BCF export: snapshot for %s (%s) failed; topic written without snapshot.png",
                    f.get("inspection_id"), lid or "?", exc_info=True)
        return None


# ----------------------------------------------------------------------------- public API
def export_bcf(findings: Sequence[dict], ctx: Optional[dict], out_path, project_name: str = DEFAULT_PROJECT_NAME,
               author: str = "bimsafe", include_safe: bool = False, ifc_filename: str = "HKUST_GGTv3.ifc", *,
               include_superseded: bool = False, rng: Optional[random.Random] = None,
               created_at: Optional[_dt.datetime] = None, snapshots: bool = True,
               tz: _dt.tzinfo = HONG_KONG_TZ) -> Path:
    """Write a BCF 2.1 zip with one topic per selected finding and return its path.

    Args:
        findings: ``Finding.to_dict()`` dicts.
        ctx: BIM context (``load_bim_context()``) for camera, snapshot and IFC header; may be None.
        out_path: target ``.bcf`` / ``.bcfzip`` file.
        include_safe: also export Safe findings (as closed "Information" topics).
        include_superseded: also export findings that are no longer current.
        rng: ``random.Random`` used for the topic / viewpoint / comment GUIDs (tests pass a seeded
            instance for reproducible output); default ``uuid.uuid4``.
        created_at: creation timestamp written to topics and comments (default: now); a naive
            value is local time in ``tz``.
        snapshots: render ``snapshot.png`` plan crops (needs matplotlib).
        tz: time zone of naive timestamps (default Hong Kong, UTC+08:00).
    """
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    new_guid = _make_guid_factory(rng)
    created_dt = created_at or _dt.datetime.now(tz)
    if created_dt.tzinfo is None:
        created_dt = created_dt.replace(tzinfo=tz)
    created = _iso(created_dt, tz)
    zip_time = created_dt.astimezone(tz).timetuple()[:6]  # zip entries carry local wall-clock time
    zip_time = tuple(max(1980, zip_time[0]) if i == 0 else v for i, v in enumerate(zip_time))

    selected = select_findings(findings, include_safe=include_safe, include_superseded=include_superseded)
    # statuses shown in snapshots = current status of every location in the input
    statuses = {}
    for f in sorted(findings, key=lambda f: (str(f.get("location_id") or ""), str(f.get("timestamp") or ""))):
        if _is_current(f) and f.get("location_id"):
            statuses[str(f["location_id"]).strip().upper()] = _normalize_status(f.get("status"))

    project_id = (ctx or {}).get("project_global_id") or new_guid()
    entries = [("bcf.version", _version_xml().encode("utf-8")),
               ("project.bcfp", _project_xml(project_id, project_name).encode("utf-8"))]
    for i, f in enumerate(selected, start=1):
        topic_guid, vp_guid, comment_guid = new_guid(), new_guid(), new_guid()
        loc = _location_entry(ctx, str(f.get("location_id") or ""))
        if loc is not None and f.get("element_id") and loc.get("global_id") != f.get("element_id"):
            loc = None  # never point the camera at a different element than the finding names
        cam = camera_for(ctx, loc) if ctx else None
        png = _snapshot_png(ctx, f, statuses) if snapshots else None
        entries.append((f"{topic_guid}/markup.bcf", _markup_xml(
            f, loc, topic_guid, vp_guid, comment_guid, i, created, author, ifc_filename, ctx,
            has_snapshot=png is not None).encode("utf-8")))
        entries.append((f"{topic_guid}/viewpoint.bcfv", _visinfo_xml(vp_guid, f, loc, cam).encode("utf-8")))
        if png is not None:
            entries.append((f"{topic_guid}/snapshot.png", png))

    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries:
            info = zipfile.ZipInfo(name, date_time=zip_time)
            info.compress_type = zipfile.ZIP_STORED if name.endswith(".png") else zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            zf.writestr(info, data)
    return out


__all__ = ["export_bcf", "select_findings", "camera_for"]
