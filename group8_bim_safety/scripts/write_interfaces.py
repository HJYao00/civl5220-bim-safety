"""Write docs/INTERFACES.md from the code (tool JSON schemas from agent/tools.py, Finding fields, CSV schemas).

    python scripts/write_interfaces.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from bimsafe import config  # noqa: E402
from bimsafe.interfaces import render_markdown  # noqa: E402


def main() -> int:
    out = config.DOCS_DIR / "INTERFACES.md"
    out.write_text(render_markdown(), encoding="utf-8")
    print(f"wrote {out.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
