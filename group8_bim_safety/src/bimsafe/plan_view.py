"""6/F plan view coloured by inspection status (SPEC section 4).

Draws the cached plan geometry of ``data/bim_context.json`` with matplotlib (Agg canvas,
no pyplot state, no network):

* walls dark grey, rooms as light outlines, doors, stair flights and other slab openings;
* access routes R1-R3 (corridor IfcSpaces) shaded with their status colour;
* floor openings O1-O3 drawn at true size and ringed with a status marker;
* status colours Safe #2E7D32, Hazard #C62828, Verification Required #F9A825, no record grey,
  always backed by a secondary encoding (status word in the label, hatch on corridors,
  marker shape on openings) so the plan stays readable in greyscale and for colour-blind readers;
* north arrow, scale bars, legend and - on the full sheet - enlarged details of the cores
  that contain the floor openings (an 800 x 600 mm opening is ~1 mm wide on a full-floor plan).

Public API: :func:`render_plan`, :func:`plan_png_bytes`, :func:`render_crop`, :func:`crop_png_bytes`.
"""
from __future__ import annotations

import io
import math
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

# No matplotlib.use(...): the module never touches the global backend (Jupyter inline, MPLBACKEND
# etc. keep working).  Every figure is a bare Figure with its own Agg canvas, so it is headless,
# thread-safe for Streamlit and leaves no pyplot state behind.
import matplotlib.transforms as mtransforms
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.collections import PolyCollection
from matplotlib.figure import Figure
from matplotlib.legend_handler import HandlerTuple
from matplotlib.lines import Line2D
from matplotlib.patches import FancyArrow, Patch, Polygon, Rectangle

STATUS_SAFE = "Safe"
STATUS_HAZARD = "Hazard"
STATUS_VERIFY = "Verification Required"
STATUS_NONE = "No record"

STATUS_COLORS: Dict[str, str] = {
    STATUS_SAFE: "#2E7D32",
    STATUS_HAZARD: "#C62828",
    STATUS_VERIFY: "#F9A825",
    STATUS_NONE: "#616161",  # dark grey: white label text keeps > 4.5:1 contrast
}
STATUS_TEXT_COLORS = {STATUS_SAFE: "white", STATUS_HAZARD: "white", STATUS_VERIFY: "#212121", STATUS_NONE: "white"}
STATUS_SHORT = {STATUS_SAFE: "SAFE", STATUS_HAZARD: "HAZARD", STATUS_VERIFY: "VERIFY", STATUS_NONE: "NO RECORD"}
STATUS_HATCH = {STATUS_SAFE: None, STATUS_HAZARD: "////", STATUS_VERIFY: "....", STATUS_NONE: None}
STATUS_MARKER = {STATUS_SAFE: "o", STATUS_HAZARD: "^", STATUS_VERIFY: "D", STATUS_NONE: "s"}
STATUS_ORDER = (STATUS_HAZARD, STATUS_VERIFY, STATUS_SAFE, STATUS_NONE)

INK = "#212121"
INK_MUTED = "#616161"
WALL = "#4D4D4D"
ROOM_EDGE = "#B4B4B4"
ROOM_FILL = "#FAFAF8"
DOOR = "#DADADA"
DOOR_EDGE = "#8C8C8C"
STAIR_FILL = "#ECEAE4"
STAIR_EDGE = "#8C8C8C"
OPENING_EDGE = "#7A7A7A"
OVERHEAD = "#ABABAB"

FONT = {"family": "DejaVu Sans"}


# ----------------------------------------------------------------------------- helpers
NO_RECORD_VALUES = {"", "no record", "none", "n/a", "na", "-"}


def normalize_status(value: Optional[str]) -> str:
    """Map a status string to one of the four display categories.

    Safe / Hazard / Verification Required (case-insensitive, "verify" accepted); empty or
    "No record" values are drawn grey.  Any other, unrecognised value is shown as
    Verification Required - never as Safe or "no record" (fail-safe asymmetry).
    """
    s = str(value if value is not None else "").strip().lower()
    if s == "safe":
        return STATUS_SAFE
    if s == "hazard":
        return STATUS_HAZARD
    if s.startswith("verif"):
        return STATUS_VERIFY
    if s in NO_RECORD_VALUES:
        return STATUS_NONE
    return STATUS_VERIFY


def _plan(ctx: dict) -> dict:
    return (ctx or {}).get("plan") or {}


def _locations(ctx: dict) -> dict:
    return (ctx or {}).get("locations") or {}


def _centroid(poly: Sequence[Sequence[float]]) -> Tuple[float, float]:
    """Area centroid of a simple polygon (falls back to the vertex mean)."""
    n = len(poly)
    if n == 0:
        return 0.0, 0.0
    a = cx = cy = 0.0
    for i in range(n):
        x0, y0 = poly[i][0], poly[i][1]
        x1, y1 = poly[(i + 1) % n][0], poly[(i + 1) % n][1]
        cr = x0 * y1 - x1 * y0
        a += cr
        cx += (x0 + x1) * cr
        cy += (y0 + y1) * cr
    if abs(a) < 1e-12:
        return sum(p[0] for p in poly) / n, sum(p[1] for p in poly) / n
    return cx / (3 * a), cy / (3 * a)


def _loc_xy(loc: dict) -> Optional[Tuple[float, float]]:
    c = loc.get("centroid")
    if c and len(c) >= 2 and c[0] is not None:
        return float(c[0]), float(c[1])
    fp = loc.get("footprint")
    return _centroid(fp) if fp else None


def _registry_items(ctx: dict, statuses: Optional[dict]) -> List[dict]:
    st = {str(k).strip().upper(): v for k, v in (statuses or {}).items()}
    items = []
    for lid, loc in sorted(_locations(ctx).items(), key=lambda kv: kv[0]):
        xy = _loc_xy(loc)
        if xy is None:
            continue
        status = normalize_status(st.get(lid.upper())) if lid.upper() in st else STATUS_NONE
        kind = "opening" if loc.get("ifc_class") == "IfcOpeningElement" else "route"
        items.append({"id": lid, "loc": loc, "xy": xy, "status": status, "kind": kind})
    return items


def _space_polygon_by_gid(ctx: dict) -> Dict[str, list]:
    return {s["global_id"]: s.get("polygon") or [] for s in _plan(ctx).get("spaces", [])}


def _in_extent(xy: Tuple[float, float], ext: Sequence[float], pad: float = 0.0) -> bool:
    return ext[0] - pad <= xy[0] <= ext[2] + pad and ext[1] - pad <= xy[1] <= ext[3] + pad


def _clip_poly_rect(poly: Sequence[Sequence[float]], ext: Sequence[float]) -> List[Tuple[float, float]]:
    """Sutherland-Hodgman clip of a polygon to an axis-aligned rectangle."""
    out = [(float(p[0]), float(p[1])) for p in poly]
    edges = ((0, ext[0], 1), (0, ext[2], -1), (1, ext[1], 1), (1, ext[3], -1))
    for axis, val, sign in edges:
        if not out:
            break
        inp, out = out, []
        for i in range(len(inp)):
            cur, prev = inp[i], inp[i - 1]
            cin = (cur[axis] - val) * sign >= 0
            pin = (prev[axis] - val) * sign >= 0
            if cin != pin:
                t = (val - prev[axis]) / (cur[axis] - prev[axis])
                out.append((prev[0] + t * (cur[0] - prev[0]), prev[1] + t * (cur[1] - prev[1])))
            if cin:
                out.append(cur)
    return out


def _poly_area(poly: Sequence[Sequence[float]]) -> float:
    n = len(poly)
    return abs(sum(poly[i][0] * poly[(i + 1) % n][1] - poly[(i + 1) % n][0] * poly[i][1] for i in range(n))) / 2


def _visible_items(ctx: dict, items: List[dict], ext: Sequence[float]) -> List[dict]:
    """Items to label inside a view; partly visible corridors get an anchor on their visible part."""
    spaces = _space_polygon_by_gid(ctx)
    inner = [ext[0] + 0.4, ext[1] + 0.4, ext[2] - 0.4, ext[3] - 0.4]
    vis = []
    for it in items:
        if _in_extent(it["xy"], inner):
            vis.append(it)
            continue
        if it["kind"] != "route":
            continue
        poly = spaces.get(it["loc"].get("global_id")) or it["loc"].get("footprint") or []
        clipped = _clip_poly_rect(poly, inner) if len(poly) >= 3 else []
        if len(clipped) >= 3 and _poly_area(clipped) > 0.4:
            vis.append({**it, "xy": _centroid(clipped)})
    return vis


# ----------------------------------------------------------------------------- drawing layers
def _draw_base(ax, ctx: dict, room_labels: bool = False, extent: Optional[Sequence[float]] = None,
               lw_scale: float = 1.0, room_fontsize: float = 5.2) -> list:
    """Rooms, stairs, other slab openings, doors and walls; returns the room-label artists."""
    plan = _plan(ctx)
    corridor_gids = {loc.get("global_id") for loc in _locations(ctx).values() if loc.get("ifc_class") == "IfcSpace"}
    # rooms that contain a registry opening are named in the opening label instead
    skip_gids = corridor_gids | {(loc.get("containing_space") or {}).get("global_id")
                                 for loc in _locations(ctx).values() if loc.get("ifc_class") == "IfcOpeningElement"}
    spaces = [s["polygon"] for s in plan.get("spaces", []) if len(s.get("polygon") or []) >= 3]
    if spaces:
        ax.add_collection(PolyCollection(spaces, facecolors=ROOM_FILL, edgecolors=ROOM_EDGE,
                                         linewidths=0.35 * lw_scale, zorder=1))
    stairs = [s["polygon"] for s in plan.get("stairs", []) if len(s.get("polygon") or []) >= 3]
    if stairs:
        ax.add_collection(PolyCollection(stairs, facecolors=STAIR_FILL, edgecolors=STAIR_EDGE,
                                         linewidths=0.4 * lw_scale, hatch="||||", zorder=2))
    openings = [o for o in plan.get("openings", []) if not o.get("location_id") and len(o.get("polygon") or []) >= 3]
    for o in openings:
        poly = o["polygon"]
        ax.add_patch(Polygon(poly, closed=True, facecolor="white", edgecolor=OPENING_EDGE,
                             linewidth=0.45 * lw_scale, zorder=3))
        if len(poly) == 4:  # void symbol: diagonals
            ax.plot([poly[0][0], poly[2][0]], [poly[0][1], poly[2][1]], color=OPENING_EDGE,
                    lw=0.35 * lw_scale, zorder=3)
            ax.plot([poly[1][0], poly[3][0]], [poly[1][1], poly[3][1]], color=OPENING_EDGE,
                    lw=0.35 * lw_scale, zorder=3)
    doors = [d["polygon"] for d in plan.get("doors", []) if len(d.get("polygon") or []) >= 3]
    if doors:
        ax.add_collection(PolyCollection(doors, facecolors=DOOR, edgecolors=DOOR_EDGE,
                                         linewidths=0.25 * lw_scale, zorder=4))
    walls = [ring for w in plan.get("walls", []) if not w.get("above_cut")
             for ring in w.get("polygons", []) if len(ring) >= 3]
    overhead = [ring for w in plan.get("walls", []) if w.get("above_cut")
                for ring in w.get("polygons", []) if len(ring) >= 3]
    if overhead:  # elements above the plan cut: light outline only (architectural convention)
        ax.add_collection(PolyCollection(overhead, facecolors="none", edgecolors=OVERHEAD,
                                         linewidths=0.4 * lw_scale, zorder=4))
    if walls:
        ax.add_collection(PolyCollection(walls, facecolors=WALL, edgecolors=WALL, linewidths=0.15, zorder=5))
    labels = []
    if room_labels:
        for s in plan.get("spaces", []):
            poly = s.get("polygon") or []
            if len(poly) < 3 or s.get("global_id") in skip_gids:
                continue
            cx, cy = _centroid(poly)
            if extent is not None and not _in_extent((cx, cy), extent, -0.6):
                continue
            txt = (s.get("long_name") or "").strip()
            nm = (s.get("name") or "").strip()
            label = f"{txt}\n{nm}" if txt and nm and nm not in txt else (txt or nm)
            labels.append(ax.text(cx, cy, label, fontsize=room_fontsize, color=INK_MUTED, ha="center", va="center",
                                  linespacing=1.0, zorder=6, clip_on=True, **FONT))
    return labels


def _draw_registry(ax, ctx: dict, items: List[dict], highlight: Optional[str], detail: bool) -> None:
    spaces = _space_polygon_by_gid(ctx)
    for it in items:
        col = STATUS_COLORS[it["status"]]
        loc = it["loc"]
        hl = highlight is not None and it["id"].upper() == str(highlight).strip().upper()
        if it["kind"] == "route":
            poly = spaces.get(loc.get("global_id")) or loc.get("footprint") or []
            if len(poly) < 3:
                continue
            ax.add_patch(Polygon(poly, closed=True, facecolor=col, alpha=0.42, edgecolor="none", zorder=7))
            hatch = STATUS_HATCH[it["status"]]
            if hatch:
                ax.add_patch(Polygon(poly, closed=True, facecolor="none", edgecolor=col, hatch=hatch,
                                     linewidth=0, zorder=7))
            ax.add_patch(Polygon(poly, closed=True, facecolor="none", edgecolor=col,
                                 linewidth=2.4 if hl else 1.1, zorder=8))
            if hl:
                ax.add_patch(Polygon(poly, closed=True, facecolor="none", edgecolor=INK,
                                     linewidth=0.9, linestyle=(0, (3, 2)), zorder=8))
        else:
            poly = loc.get("footprint") or []
            if len(poly) >= 3:
                ax.add_patch(Polygon(poly, closed=True, facecolor=col, edgecolor=INK,
                                     linewidth=0.6 if detail else 0.3, zorder=9))
                if detail and len(poly) == 4:
                    for a, b in ((0, 2), (1, 3)):
                        ax.plot([poly[a][0], poly[b][0]], [poly[a][1], poly[b][1]], color=INK, lw=0.5, zorder=9)
            x, y = it["xy"]
            ms = _marker_size(ax, poly, 13.0 if detail else 11.0, it["status"])
            ax.plot([x], [y], marker=STATUS_MARKER[it["status"]], ms=ms + (4 if hl else 0),
                    mfc="none", mec=col, mew=2.2 if hl else 1.8, zorder=10, linestyle="none")
            if hl:
                ax.plot([x], [y], marker=STATUS_MARKER[it["status"]], ms=ms + 8,
                        mfc="none", mec=INK, mew=0.8, zorder=10, linestyle="none")


def _marker_size(ax, poly: Sequence[Sequence[float]], base: float, status: str) -> float:
    """Marker size (points) that always rings the opening polygon, whatever the zoom."""
    if len(poly) < 3:
        return base
    xs = [p[0] for p in poly]
    ys = [p[1] for p in poly]
    a = ax.transData.transform((min(xs), min(ys)))
    b = ax.transData.transform((max(xs), max(ys)))
    diag_pt = math.hypot(b[0] - a[0], b[1] - a[1]) * 72.0 / ax.figure.dpi
    factor = {STATUS_HAZARD: 1.6, STATUS_VERIFY: 1.5}.get(status, 1.25)
    return max(base, diag_pt * factor + 3.0)


def _room_name(loc: dict) -> str:
    cs = loc.get("containing_space") or {}
    ln, nm = (cs.get("long_name") or "").strip(), (cs.get("name") or "").strip()
    if ln and nm and nm not in ln:
        return f"{ln} {nm}"
    return ln or nm


def _label_text(it: dict, show_status: bool, with_room: bool = False) -> str:
    txt = f"{it['id']}  {STATUS_SHORT[it['status']]}" if show_status else it["id"]
    if with_room and it["kind"] == "opening" and _room_name(it["loc"]):
        txt += "\n" + _room_name(it["loc"])
    return txt


def _make_label(ax, it: dict, offset: Tuple[float, float], text: str, fontsize: float, hl: bool):
    col = STATUS_COLORS[it["status"]]
    return ax.annotate(
        text, xy=it["xy"], xytext=offset, textcoords="offset points", ha="center", va="center",
        fontsize=fontsize, fontweight="bold", linespacing=1.15, color=STATUS_TEXT_COLORS[it["status"]],
        zorder=12, annotation_clip=False,
        bbox=dict(boxstyle="round,pad=0.28", fc=col, ec=INK if hl else "white", lw=1.2 if hl else 0.8),
        arrowprops=(None if offset == (0.0, 0.0) else dict(arrowstyle="-", color=INK, lw=0.7, shrinkA=0, shrinkB=5)),
        **FONT)


def _label_box(ann, renderer):
    """Display-space box of a label including its rounded background (positions refreshed first)."""
    ann.update_positions(renderer)
    ann.update_bbox_position_size(renderer)
    patch = ann.get_bbox_patch()
    return patch.get_window_extent(renderer) if patch is not None else ann.get_window_extent(renderer)


def _place_labels(ax, items: List[dict], highlight: Optional[str], show_status: bool = True,
                  fontsize: float = 8.0, with_room: bool = False, hard: Iterable = (),
                  soft: Iterable = ()) -> None:
    """Greedy, deterministic label placement with leader lines.

    Labels stay inside the axes and never overlap each other, opening markers or the ``hard``
    artists (scale bar, north arrow).  ``soft`` artists (room names) are avoided when possible
    and hidden when a status label has to sit on top of them.
    """
    fig = ax.figure
    renderer = fig.canvas.get_renderer()
    ax_bb = ax.get_window_extent(renderer)
    hard_boxes = [a.get_window_extent(renderer) for a in hard]
    soft_boxes = [(t, t.get_window_extent(renderer)) for t in soft if t.get_visible()]
    for t, sb in soft_boxes:  # room names cut by the frame or under the scale bar / north arrow are dropped
        if any(sb.overlaps(h) for h in hard_boxes) or not (
                sb.x0 >= ax_bb.x0 and sb.x1 <= ax_bb.x1 and sb.y0 >= ax_bb.y0 and sb.y1 <= ax_bb.y1):
            t.set_visible(False)
    soft_boxes = [(t, sb) for t, sb in soft_boxes if t.get_visible()]
    marker_boxes = []
    for it in items:
        if it["kind"] == "opening":
            ms = _marker_size(ax, it["loc"].get("footprint") or [], 13.0, it["status"])
            r_px = (ms / 2.0 + 2.0) * fig.dpi / 72.0
            px, py = ax.transData.transform(it["xy"])
            marker_boxes.append(mtransforms.Bbox.from_extents(px - r_px, py - r_px, px + r_px, py + r_px))
    base = [(1, 1), (1, -1), (-1, 1), (-1, -1), (1, 0), (-1, 0), (0, 1), (0, -1)]
    placed = []
    for it in sorted(items, key=lambda it: (it["kind"] != "opening", it["id"])):
        hl = highlight is not None and it["id"].upper() == str(highlight).strip().upper()
        text = _label_text(it, show_status, with_room)
        cands: List[Tuple[float, float]] = [(0.0, 0.0)] if it["kind"] == "route" else []
        for dist in (24, 36, 50, 66, 84):
            cands += [(dx * dist * 1.1, dy * dist * 0.75) for dx, dy in base]
        chosen = None
        for strict in (True, False):
            for off in cands:
                ann = _make_label(ax, it, off, text, fontsize, hl)
                bb = _label_box(ann, renderer)
                pad = bb.expanded(1.08, 1.35)
                ok = (bb.x0 >= ax_bb.x0 + 3 and bb.x1 <= ax_bb.x1 - 3 and bb.y0 >= ax_bb.y0 + 3
                      and bb.y1 <= ax_bb.y1 - 3
                      and not any(pad.overlaps(b) for b in placed)
                      and not any(pad.overlaps(b) for b in hard_boxes)
                      and not any(pad.overlaps(b) for b in marker_boxes))
                if ok and strict:
                    ok = not any(pad.overlaps(b) for _, b in soft_boxes)
                if ok:
                    chosen = (ann, pad)
                    break
                ann.remove()
            if chosen:
                break
        if chosen is None:  # crowded view: accept the first offset candidate
            ann = _make_label(ax, it, cands[1] if len(cands) > 1 else cands[0], text, fontsize, hl)
            chosen = (ann, _label_box(ann, renderer))
        placed.append(chosen[1])
    for t, sb in soft_boxes:
        if any(sb.overlaps(p) for p in placed):
            t.set_visible(False)


def _scale_bar(ax, extent: Sequence[float], fontsize: float = 7.0) -> list:
    """Alternating black/white scale bar in the lower-left corner; returns its artists."""
    w = extent[2] - extent[0]
    hgt = extent[3] - extent[1]
    nice = [1, 2, 5, 10, 20, 50]
    length = max(n for n in nice if n <= max(w * 0.22, 1))
    seg = length / 2 if length >= 2 else length
    h = hgt * 0.012
    x0 = extent[0] + w * 0.04
    y0 = extent[1] + hgt * 0.045
    n = int(round(length / seg))
    arts = []
    for i in range(n):
        arts.append(ax.add_patch(Rectangle((x0 + i * seg, y0), seg, h, facecolor=INK if i % 2 == 0 else "white",
                                           edgecolor=INK, linewidth=0.6, zorder=13)))
    halo = dict(boxstyle="square,pad=0.12", fc="white", ec="none", alpha=0.85)
    arts.append(ax.text(x0, y0 + h * 1.9, "0", fontsize=fontsize, ha="center", va="bottom", color=INK,
                        zorder=13, bbox=halo, **FONT))
    arts.append(ax.text(x0 + length, y0 + h * 1.9, f"{length:g} m", fontsize=fontsize, ha="center",
                        va="bottom", color=INK, zorder=13, bbox=halo, **FONT))
    return arts


def _north_arrow(ax, extent: Sequence[float], north_deg: float = 0.0, size_frac: float = 0.07,
                 fontsize: float = 8.0) -> list:
    """North arrow in the upper-right corner (rotated by true north); returns its artists."""
    w, h = extent[2] - extent[0], extent[3] - extent[1]
    L = min(w, h) * size_frac
    cx = extent[2] - w * 0.045
    cy = extent[3] - h * 0.06 - L
    a = math.radians(north_deg)
    dx, dy = -math.sin(a) * L, math.cos(a) * L
    arrow = ax.add_patch(FancyArrow(cx - dx / 2, cy - dy / 2, dx, dy, width=L * 0.16, head_width=L * 0.5,
                                    head_length=L * 0.45, length_includes_head=True, color=INK, zorder=13))
    txt = ax.text(cx + dx * 0.75, cy + dy * 0.75 + L * 0.12, "N", fontsize=fontsize, fontweight="bold", ha="center",
                  va="bottom", color=INK, zorder=13, **FONT)
    return [arrow, txt]


LEGEND_NOTE = "Status: fill = access route R1\u2013R3, marker = floor opening O1\u2013O3"


def _legend_handles(statuses_only: bool = False) -> Tuple[list, list]:
    """(handles, labels) - each status shows its fill/hatch swatch and its opening marker shape."""
    hs, labels = [], []
    for st in STATUS_ORDER:
        col = STATUS_COLORS[st]
        hs.append((Patch(facecolor=col, edgecolor="white", hatch=STATUS_HATCH[st] or "", alpha=0.85),
                   Line2D([], [], marker=STATUS_MARKER[st], ms=6.5, mfc="none", mec=col, mew=1.5, ls="none")))
        labels.append(st)
    if statuses_only:
        return hs, labels
    for h, lab in (
        (Patch(facecolor=WALL, edgecolor=WALL), "Wall (cut at 1.2 m)"),
        (Patch(facecolor="none", edgecolor=OVERHEAD), "Wall above cut"),
        (Patch(facecolor=DOOR, edgecolor=DOOR_EDGE), "Door"),
        (Patch(facecolor=STAIR_FILL, edgecolor=STAIR_EDGE, hatch="||||"), "Stair"),
        (Patch(facecolor="white", edgecolor=OPENING_EDGE), "Other slab opening"),
    ):
        hs.append(h)
        labels.append(lab)
    return hs, labels


def _add_legend(target, fontsize: float, ncol: int, statuses_only: bool = False, **kw):
    hs, labels = _legend_handles(statuses_only)
    return target.legend(hs, labels, handler_map={tuple: HandlerTuple(ndivide=None, pad=0.4)}, ncol=ncol,
                         fontsize=fontsize, frameon=False, handlelength=2.6, handletextpad=0.5,
                         columnspacing=1.2, borderaxespad=0.2, **kw)


def _fit_extent(ext: Sequence[float], ax, fig) -> List[float]:
    """Grow an extent so that it matches the aspect ratio of the axes box (equal scale)."""
    pos = ax.get_position()
    fw, fh = fig.get_size_inches()
    box_ratio = (pos.width * fw) / max(pos.height * fh, 1e-9)
    x0, y0, x1, y1 = ext
    w, h = x1 - x0, y1 - y0
    if w / h < box_ratio:
        nw = h * box_ratio
        x0, x1 = (x0 + x1) / 2 - nw / 2, (x0 + x1) / 2 + nw / 2
    else:
        nh = w / box_ratio
        y0, y1 = (y0 + y1) / 2 - nh / 2, (y0 + y1) / 2 + nh / 2
    return [x0, y0, x1, y1]


def _style_axes(ax, extent: Sequence[float], frame_color: str = "#9E9E9E") -> None:
    ax.set_xlim(extent[0], extent[2])
    ax.set_ylim(extent[1], extent[3])
    ax.set_aspect("equal", adjustable="box")
    ax.set_xticks([])
    ax.set_yticks([])
    for sp in ax.spines.values():
        sp.set_color(frame_color)
        sp.set_linewidth(0.6)


def _clusters(items: List[dict], link_m: float = 12.0, max_clusters: int = 2) -> List[List[dict]]:
    """Group registry openings that are close together (single linkage), at most ``max_clusters``."""
    ops = [it for it in items if it["kind"] == "opening"]
    groups = [[it] for it in ops]

    def dist(a, b):
        return min(math.dist(p["xy"], q["xy"]) for p in a for q in b)

    merged = True
    while merged and len(groups) > 1:
        merged = False
        best = None
        for i in range(len(groups)):
            for j in range(i + 1, len(groups)):
                d = dist(groups[i], groups[j])
                if best is None or d < best[0]:
                    best = (d, i, j)
        if best and (best[0] <= link_m or len(groups) > max_clusters):
            _, i, j = best
            groups[i] = groups[i] + groups[j]
            del groups[j]
            merged = True
    for g in groups:
        g.sort(key=lambda it: it["id"])
    groups.sort(key=lambda g: g[0]["id"])
    return groups


def _cluster_extent(group: List[dict], margin: float = 3.6, min_w: float = 10.0, min_h: float = 8.0) -> List[float]:
    xs = [p[0] for it in group for p in (it["loc"].get("footprint") or [it["xy"]])]
    ys = [p[1] for it in group for p in (it["loc"].get("footprint") or [it["xy"]])]
    x0, x1, y0, y1 = min(xs) - margin, max(xs) + margin, min(ys) - margin, max(ys) + margin
    if x1 - x0 < min_w:
        c = (x0 + x1) / 2
        x0, x1 = c - min_w / 2, c + min_w / 2
    if y1 - y0 < min_h:
        c = (y0 + y1) / 2
        y0, y1 = c - min_h / 2, c + min_h / 2
    return [x0, y0, x1, y1]


def _new_figure(figsize: Tuple[float, float], dpi: int = 150) -> Figure:
    fig = Figure(figsize=figsize, dpi=dpi, facecolor="white")
    FigureCanvasAgg(fig)
    return fig


def _empty_figure(message: str, ax=None) -> Figure:
    if ax is None:
        fig = _new_figure((8, 5))
        ax = fig.add_subplot(111)
    else:
        fig = ax.figure
    ax.set_axis_off()
    ax.text(0.5, 0.5, message, ha="center", va="center", fontsize=11, color=INK_MUTED,
            transform=ax.transAxes, wrap=True, **FONT)
    return fig


# ----------------------------------------------------------------------------- layouts
LAYOUTS = ("sheet", "report")
REPORT_WIDTH_MM = 170.0   # layout="report" is drawn 1:1 for this print width (A4 portrait text block)
REPORT_DPI = 200

# font sizes in points *as printed*: the report layout is designed to be placed at 170 mm width
_STYLE = {
    "sheet": {"label": 7.6, "detail_label": 7.0, "room": 5.2, "legend": 7.4, "scale": 7.0, "detail_scale": 6.5,
              "north": 8.0, "detail_title": 8.5, "title": 13.0, "subtitle": 8.0, "frame_letter": 8.0},
    "report": {"label": 7.5, "detail_label": 7.2, "room": 5.2, "legend": 6.8, "scale": 6.5, "detail_scale": 6.5,
               "north": 7.5, "detail_title": 8.0, "title": 9.0, "subtitle": 6.8, "frame_letter": 7.5},
}


def _draw_main_and_details(fig, ax_main, det_axes, groups, ctx: dict, items: List[dict], highlight: Optional[str],
                           main_ext: Sequence[float], north: float, st: dict) -> None:
    """Shared drawing of the full-floor plan plus the enlarged core details."""
    main_ext = _fit_extent(main_ext, ax_main, fig)
    _style_axes(ax_main, main_ext)
    _draw_base(ax_main, ctx, lw_scale=0.8)
    _draw_registry(ax_main, ctx, items, highlight, detail=False)
    main_hard = _scale_bar(ax_main, main_ext, fontsize=st["scale"]) + \
        _north_arrow(ax_main, main_ext, north, fontsize=st["north"])

    det_letters = "ABCDEFGH"
    det_art = []
    for i, (dax, grp) in enumerate(zip(det_axes, groups)):
        ext = _fit_extent(_cluster_extent(grp), dax, fig)
        _style_axes(dax, ext, frame_color=INK_MUTED)
        soft = _draw_base(dax, ctx, room_labels=True, extent=ext, lw_scale=1.2, room_fontsize=st["room"])
        _draw_registry(dax, ctx, items, highlight, detail=True)
        det_art.append((soft, _scale_bar(dax, ext, fontsize=st["detail_scale"])))
        ids = ", ".join(it["id"] for it in grp)
        dax.set_title(f"Detail {det_letters[i]} \u2013 {ids}", fontsize=st["detail_title"], color=INK, loc="left",
                      pad=3, fontweight="bold", **FONT)
        # detail frame on the main plan
        ax_main.add_patch(Rectangle((ext[0], ext[1]), ext[2] - ext[0], ext[3] - ext[1], fill=False,
                                    edgecolor=INK_MUTED, linewidth=0.8, linestyle=(0, (4, 2)), zorder=11))
        main_hard.append(ax_main.text(ext[0] + 0.35, ext[3] - 0.35, det_letters[i], fontsize=st["frame_letter"],
                                      fontweight="bold", color=INK_MUTED, ha="left", va="top", zorder=11,
                                      bbox=dict(boxstyle="square,pad=0.15", fc="white", ec="none"), **FONT))

    fig.canvas.draw()  # layout is final: label placement needs real pixel extents
    _place_labels(ax_main, _visible_items(ctx, items, main_ext), highlight, fontsize=st["label"], hard=main_hard)
    for dax, (soft, hard) in zip(det_axes, det_art):
        x0, x1 = dax.get_xlim()
        y0, y1 = dax.get_ylim()
        vis = _visible_items(ctx, items, (x0, y0, x1, y1))
        _place_labels(dax, vis, highlight, fontsize=st["detail_label"], with_room=True, hard=hard, soft=soft)


def _subtitle(ctx: dict) -> str:
    sub = f"Source: {ctx.get('source_ifc', '')} ({ctx.get('ifc_schema', '')}), storey {ctx.get('storey', '')}"
    if ctx.get("storey_elevation_m") is not None:
        sub += f" at +{ctx['storey_elevation_m']:.2f} m"
    return sub + " \u2013 registry locations coloured by current inspection status"


def report_layout_size_mm(ctx: Optional[dict], details: bool = True, title: Optional[str] = None) -> Tuple[float, float]:
    """Printed (width, height) in mm of ``render_plan(..., layout="report")`` for this context."""
    return _report_geometry(ctx, details, title)["size_mm"]


def _report_geometry(ctx: Optional[dict], details: bool, title: Optional[str]) -> dict:
    plan = _plan(ctx or {})
    b = plan.get("bounds") or [0, 0, 1, 1]
    pad = 1.5
    ext = [b[0] - pad, b[1] - pad, b[2] + pad, b[3] + pad]
    groups = _clusters(_registry_items(ctx or {}, None)) if details else []
    W, m, gap = REPORT_WIDTH_MM, 2.0, 3.0
    inner = W - 2 * m
    main_h = min(max(inner * (ext[3] - ext[1]) / max(ext[2] - ext[0], 1e-9), 60.0), 140.0)
    title_h = 9.0 if title else 0.0
    det_title_h, det_h = (5.0, 54.0) if groups else (0.0, 0.0)
    legend_h = 15.0
    H = m + title_h + main_h + (gap + det_title_h + det_h if groups else 0.0) + gap + legend_h + m
    return {"W": W, "H": H, "m": m, "gap": gap, "inner": inner, "main_h": main_h, "title_h": title_h,
            "det_title_h": det_title_h, "det_h": det_h, "legend_h": legend_h, "ext": ext, "groups": groups,
            "size_mm": (round(W, 1), round(H, 1))}


# ----------------------------------------------------------------------------- public API
def render_plan(ctx: Optional[dict], statuses: Optional[Dict[str, str]] = None, highlight: Optional[str] = None,
                title: Optional[str] = None, ax=None, *, details: bool = True,
                extent: Optional[Sequence[float]] = None, layout: str = "sheet") -> Figure:
    """Render the storey plan coloured by inspection status.

    Args:
        ctx: BIM context dict (``load_bim_context()``); ``None`` gives a placeholder figure.
        statuses: ``{location_id: status}`` - Safe / Hazard / Verification Required; empty or
            "No record" values are grey, unrecognised values are shown as Verification Required.
        highlight: a location id to emphasise (thicker outline, dashed halo).
        title: figure title (sheet default "<storey> plan - inspection status"; the report
            layout has no title unless one is given).
        ax: draw the full-floor plan into this existing axes instead of a new sheet
            (no detail panels; status legend inside the axes).
        details: add enlarged detail panels of the cores that contain the floor openings.
        extent: optional ``[xmin, ymin, xmax, ymax]`` (context coordinates) for the main view
            (sheet layout only; disables the detail panels).
        layout: ``"sheet"`` (default; 11 x 7 in landscape for the app / slides) or ``"report"``
            (portrait, designed to be printed 1:1 at 170 mm width on A4: status labels >= 7 pt,
            legend 6.8 pt, room names 5.2 pt in the details only; see :func:`report_layout_size_mm`).

    Returns:
        The matplotlib Figure (Agg canvas attached; save with ``fig.savefig``).
    """
    if layout not in LAYOUTS:
        raise ValueError(f"layout must be one of {LAYOUTS}, not {layout!r}")
    if not ctx or not _plan(ctx).get("bounds"):
        return _empty_figure("BIM plan not available\n(no BIM context loaded)", ax)
    plan = _plan(ctx)
    items = _registry_items(ctx, statuses)
    b = plan["bounds"]
    pad = 1.5
    full = [b[0] - pad, b[1] - pad, b[2] + pad, b[3] + pad]
    north = float(plan.get("true_north_deg", 0.0) or 0.0)
    storey = ctx.get("storey", "")

    if ax is not None:
        fig = ax.figure
        if not hasattr(fig.canvas, "get_renderer"):
            FigureCanvasAgg(fig)
        main_ext = _fit_extent(list(extent) if extent else full, ax, fig)
        _style_axes(ax, main_ext)
        _draw_base(ax, ctx, lw_scale=0.8)
        _draw_registry(ax, ctx, items, highlight, detail=False)
        hard = _scale_bar(ax, main_ext) + _north_arrow(ax, main_ext, north)
        if title is None:
            title = f"{storey} plan \u2013 inspection status".strip()
        if title:
            ax.set_title(title, fontsize=10, color=INK, loc="left", **FONT)
        leg = _add_legend(ax, 6.5, 1, statuses_only=True, loc="lower right")
        fig.canvas.draw()
        _place_labels(ax, _visible_items(ctx, items, main_ext), highlight, fontsize=7.0, hard=hard + [leg])
        return fig

    if layout == "report":
        st = _STYLE["report"]
        g = _report_geometry(ctx, details, title)
        W, H, m = g["W"], g["H"], g["m"]
        fig = _new_figure((W / 25.4, H / 25.4), dpi=REPORT_DPI)

        def box(x_mm: float, top_mm: float, w_mm: float, h_mm: float) -> List[float]:
            return [x_mm / W, 1 - (top_mm + h_mm) / H, w_mm / W, h_mm / H]

        y = m + g["title_h"]
        ax_main = fig.add_axes(box(m, y, g["inner"], g["main_h"]))
        y += g["main_h"]
        det_axes = []
        if g["groups"]:
            y += g["gap"] + g["det_title_h"]
            n = len(g["groups"])
            w_each = (g["inner"] - 4.0 * (n - 1)) / n
            det_axes = [fig.add_axes(box(m + i * (w_each + 4.0), y, w_each, g["det_h"])) for i in range(n)]
            y += g["det_h"]
        _draw_main_and_details(fig, ax_main, det_axes, g["groups"], ctx, items, highlight, g["ext"], north, st)
        if title:
            fig.text(m / W, 1 - (m + 3.0) / H, title, fontsize=st["title"], fontweight="bold", color=INK,
                     ha="left", va="center", **FONT)
            fig.text(m / W, 1 - (m + 7.0) / H, _subtitle(ctx), fontsize=st["subtitle"], color=INK_MUTED,
                     ha="left", va="center", **FONT)
        y += g["gap"]
        fig.text(m / W, 1 - (y + 1.5) / H, LEGEND_NOTE, fontsize=st["legend"], color=INK_MUTED, ha="left",
                 va="center", **FONT)
        _add_legend(fig, st["legend"], 5, loc="upper left", bbox_to_anchor=(m / W - 0.004, 1 - (y + 3.0) / H))
        return fig

    st = _STYLE["sheet"]
    if title is None:
        title = f"{storey} plan \u2013 inspection status".strip()
    groups = _clusters(items) if (details and extent is None) else []
    n_det = len(groups)
    fig = _new_figure((11.0, 7.0) if n_det else (9.0, 7.4))
    if n_det:
        gs = fig.add_gridspec(n_det, 2, width_ratios=[2.25, 1.0], left=0.015, right=0.985, top=0.915,
                              bottom=0.135, wspace=0.04, hspace=0.12)
        ax_main = fig.add_subplot(gs[:, 0])
        det_axes = [fig.add_subplot(gs[i, 1]) for i in range(n_det)]
    else:
        ax_main = fig.add_axes([0.015, 0.14, 0.97, 0.775])
        det_axes = []
    _draw_main_and_details(fig, ax_main, det_axes, groups, ctx, items, highlight,
                           list(extent) if extent else full, north, st)
    fig.text(0.015, 0.965, title, fontsize=st["title"], fontweight="bold", color=INK, ha="left", va="center", **FONT)
    fig.text(0.015, 0.932, _subtitle(ctx), fontsize=st["subtitle"], color=INK_MUTED, ha="left", va="center", **FONT)
    fig.text(0.015, 0.105, LEGEND_NOTE, fontsize=st["legend"], color=INK_MUTED, ha="left", va="center", **FONT)
    _add_legend(fig, st["legend"], 5, loc="upper left", bbox_to_anchor=(0.010, 0.092))
    return fig


def render_crop(ctx: Optional[dict], location_id: Optional[str] = None,
                center: Optional[Tuple[float, float]] = None, size_m: float = 14.0,
                statuses: Optional[Dict[str, str]] = None, highlight: Optional[str] = None,
                title: Optional[str] = None, figsize: Tuple[float, float] = (6.0, 6.0)) -> Figure:
    """Square plan crop around a registry location (or a centre point) - used for BCF snapshots.

    An unknown / missing location gives a whole-storey overview; room names are only drawn
    when the crop is smaller than 25 m (otherwise they would pile up).
    """
    if not ctx or not _plan(ctx).get("bounds"):
        return _empty_figure("BIM plan not available", None)
    if center is None:
        loc = (_locations(ctx) or {}).get(location_id or "") if location_id else None
        if loc is None and location_id:
            loc = next((v for k, v in _locations(ctx).items() if k.upper() == location_id.strip().upper()), None)
        xy = _loc_xy(loc) if loc else None
        if xy is None:
            b = _plan(ctx)["bounds"]
            xy = ((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)
            size_m = max(b[2] - b[0], b[3] - b[1]) + 3
        center = xy
    half = size_m / 2.0
    ext = [center[0] - half, center[1] - half, center[0] + half, center[1] + half]
    fig = _new_figure(figsize)
    ax = fig.add_axes([0.02, 0.09, 0.96, 0.84])
    items = _registry_items(ctx, statuses)
    ext = _fit_extent(ext, ax, fig)
    _style_axes(ax, ext)
    soft = _draw_base(ax, ctx, room_labels=size_m < 25.0, extent=ext, lw_scale=1.2 if size_m < 25.0 else 0.8)
    _draw_registry(ax, ctx, items, highlight or location_id, detail=size_m < 25.0)
    hard = _scale_bar(ax, ext) + _north_arrow(ax, ext, float(_plan(ctx).get("true_north_deg", 0.0) or 0.0),
                                              size_frac=0.06)
    fig.canvas.draw()
    vis = _visible_items(ctx, items, ext)
    _place_labels(ax, vis, highlight or location_id, fontsize=8, with_room=size_m < 25.0, hard=hard, soft=soft)
    if title is None:
        title = f"{ctx.get('storey', '')} - {location_id}" if location_id else ctx.get("storey", "")
    fig.text(0.02, 0.965, title, fontsize=10, fontweight="bold", color=INK, ha="left", va="center", **FONT)
    _add_legend(fig, 6.8, 4, statuses_only=True, loc="lower left", bbox_to_anchor=(0.01, 0.0))
    return fig


def _to_png(fig: Figure, dpi: int) -> bytes:
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=dpi, facecolor="white")
    return buf.getvalue()


def plan_png_bytes(ctx: Optional[dict], statuses: Optional[Dict[str, str]] = None,
                   highlight: Optional[str] = None, dpi: int = 150, title: Optional[str] = None,
                   layout: str = "sheet") -> bytes:
    """PNG bytes of :func:`render_plan`.

    ``layout="sheet"`` (default) for the app and slides; ``layout="report"`` for the PDF: place
    the image at 170 mm width (height = 170 mm x pixel height / pixel width, see
    :func:`report_layout_size_mm`); ``dpi=200`` is recommended there.
    """
    return _to_png(render_plan(ctx, statuses=statuses, highlight=highlight, title=title, layout=layout), dpi)


def crop_png_bytes(ctx: Optional[dict], location_id: Optional[str] = None, statuses: Optional[Dict[str, str]] = None,
                   size_m: float = 14.0, dpi: int = 150, title: Optional[str] = None) -> bytes:
    """PNG bytes of :func:`render_crop` (BCF snapshot)."""
    return _to_png(render_crop(ctx, location_id=location_id, statuses=statuses, size_m=size_m, title=title), dpi)


__all__ = ["STATUS_COLORS", "LAYOUTS", "REPORT_WIDTH_MM", "normalize_status", "render_plan", "plan_png_bytes",
           "render_crop", "crop_png_bytes", "report_layout_size_mm"]
