"""Build data/bim_context.json from the IFC model (needs ifcopenshell + shapely).

    python scripts/build_bim_context.py [--ifc data/model/HKUST_GGTv3.ifc]
                                        [--registry data/bim_locations.csv]
                                        [--storey 6/F] [-o data/bim_context.json]

The JSON is committed so that the app, agent and reports run without IfcOpenShell.
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from bimsafe.ifc_context import (  # noqa: E402
    DEFAULT_CONTEXT_PATH, DEFAULT_IFC_PATH, DEFAULT_REGISTRY_PATH, build_bim_context, write_bim_context,
)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--ifc", default=str(DEFAULT_IFC_PATH))
    p.add_argument("--registry", default=str(DEFAULT_REGISTRY_PATH))
    p.add_argument("--storey", default="6/F")
    p.add_argument("-o", "--out", default=str(DEFAULT_CONTEXT_PATH))
    a = p.parse_args(argv)

    t0 = time.perf_counter()
    ctx = build_bim_context(a.ifc, a.registry, storey=a.storey)
    out = write_bim_context(ctx, a.out)
    dt = time.perf_counter() - t0
    plan = ctx["plan"]
    print(f"OK: {out} ({out.stat().st_size / 1024:.0f} kB) in {dt:.1f} s")
    print(f"  storey {ctx['storey']} @ {ctx['storey_elevation_m']} m, origin {ctx['origin']}")
    print(f"  plan: {len(plan['spaces'])} spaces, {len(plan['walls'])} walls, {len(plan['doors'])} doors, "
          f"{len(plan['stairs'])} stair parts, {len(plan['openings'])} openings")
    for lid, loc in ctx["locations"].items():
        print(f"  {lid}: {loc['summary']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
