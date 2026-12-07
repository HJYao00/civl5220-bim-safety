"""Write docs/REGULATORY_MATRIX.md from data/checklist.json (rule -> condition -> status -> clause -> action).

    python scripts/write_regulatory_matrix.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from bimsafe import config  # noqa: E402
from bimsafe.checklist import load_checklist  # noqa: E402
from bimsafe.regulatory import render_markdown  # noqa: E402


def main() -> int:
    out = config.DOCS_DIR / "REGULATORY_MATRIX.md"
    out.write_text(render_markdown(load_checklist(config.CHECKLIST_JSON)), encoding="utf-8")
    print(f"wrote {out.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
