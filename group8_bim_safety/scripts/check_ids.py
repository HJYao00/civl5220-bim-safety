"""Check the IFC model against the project's IDS (buildingSMART Information Delivery Specification).

    python scripts/check_ids.py [--ids data/requirements.ids] [--ifc data/model/HKUST_GGTv3.ifc]
                                [--html outputs/ids_report.html] [--quiet]

1. validates data/requirements.ids against the IDS 1.0 XSD (vendored in tests/schemas/ids, no network);
2. runs IfcTester on the model and prints one PASS/FAIL line per specification;
3. writes an HTML report (IfcTester's reporter.Html) to outputs/ids_report.html.

Exit code 0 when every specification passes, 1 when any fails, 2 when the tools or the input
files are missing.
"""
from __future__ import annotations

import argparse
import re
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_IDS = ROOT / "data" / "requirements.ids"
DEFAULT_IFC = ROOT / "data" / "model" / "HKUST_GGTv3.ifc"
DEFAULT_HTML = ROOT / "outputs" / "ids_report.html"
IDS_XSD = ROOT / "tests" / "schemas" / "ids" / "ids.xsd"


def validate_ids_xml(ids_path: Path, xsd_path: Path = IDS_XSD) -> None:
    """Raise if the IDS file is not valid against the IDS 1.0 XSD (offline)."""
    import xmlschema

    xmlschema.XMLSchema(str(xsd_path), allow="local").validate(str(ids_path))


def run_check(ids_path: Path = DEFAULT_IDS, ifc_path: Path = DEFAULT_IFC, html_path: Path | None = DEFAULT_HTML,
              console: bool = True) -> dict:
    """Validate the model against the IDS; return a summary dict (also usable from tests)."""
    import ifcopenshell
    from ifctester import ids as ids_mod
    from ifctester import reporter

    if IDS_XSD.is_file():
        validate_ids_xml(ids_path)
    spec = ids_mod.open(str(ids_path), validate=True)
    model = ifcopenshell.open(str(ifc_path))
    t0 = time.perf_counter()
    spec.validate(model)
    elapsed = time.perf_counter() - t0
    if console:
        reporter.Console(spec, use_colour=False).report()
    if html_path is not None:
        html_path = Path(html_path)
        html_path.parent.mkdir(parents=True, exist_ok=True)
        rep = reporter.Html(spec)
        rep.report()
        rep.to_file(str(html_path))
    results = []
    for s in spec.specifications:
        ident = getattr(s, "identifier", "") or ""
        if not ident:  # IfcTester 0.9 does not parse the identifier attribute; names start with it
            m = re.match(r"^([A-Z]+-\d+)\b", s.name or "")
            ident = m.group(1) if m else ""
        results.append({"name": s.name, "identifier": ident,
                        "status": bool(s.status), "applicable": len(getattr(s, "applicable_entities", []) or [])})
    return {"ids": str(ids_path), "ifc": str(ifc_path), "schema": model.schema, "seconds": round(elapsed, 2),
            "passed": all(r["status"] for r in results), "specifications": results,
            "html": str(html_path) if html_path else ""}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--ids", default=str(DEFAULT_IDS))
    p.add_argument("--ifc", default=str(DEFAULT_IFC))
    p.add_argument("--html", default=str(DEFAULT_HTML), help="HTML report path ('' to skip)")
    p.add_argument("--quiet", action="store_true", help="only print the summary")
    a = p.parse_args(argv)
    try:
        import ifcopenshell  # noqa: F401
        import ifctester  # noqa: F401
    except ImportError as exc:
        print(f"ifcopenshell / ifctester not installed ({exc}); pip install ifcopenshell ifctester")
        return 2
    for label, path in (("IDS file", a.ids), ("IFC model", a.ifc)):
        if not Path(path).is_file():
            print(f"{label} not found: {path}")
            return 2
    res = run_check(Path(a.ids), Path(a.ifc), Path(a.html) if a.html else None, console=not a.quiet)
    print()
    for r in res["specifications"]:
        print(f"[{'PASS' if r['status'] else 'FAIL'}] {r['name']} ({r['applicable']} applicable)")
    n_ok = sum(r["status"] for r in res["specifications"])
    print(f"\nIDS result: {'PASS' if res['passed'] else 'FAIL'} - {n_ok}/{len(res['specifications'])} specifications "
          f"passed on {Path(res['ifc']).name} ({res['schema']}) in {res['seconds']} s")
    if res["html"]:
        print(f"HTML report: {res['html']}")
    return 0 if res["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
