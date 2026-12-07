"""Project paths and default settings (no global mutable state).

All paths are absolute and derived from this file's location, so scripts, tests and
the Streamlit app work from any working directory without an install step.
"""
from __future__ import annotations

from datetime import timedelta
from pathlib import Path

PROJECT_ROOT: Path = Path(__file__).resolve().parents[2]
SRC_DIR: Path = PROJECT_ROOT / "src"
DATA_DIR: Path = PROJECT_ROOT / "data"
OUTPUTS_DIR: Path = PROJECT_ROOT / "outputs"
DOCS_DIR: Path = PROJECT_ROOT / "docs"

REGISTRY_CSV: Path = DATA_DIR / "bim_locations.csv"
REGISTRY_DETAILS_CSV: Path = DATA_DIR / "bim_locations_details.csv"
CHECKLIST_JSON: Path = DATA_DIR / "checklist.json"
CORE_RECORDS_CSV: Path = DATA_DIR / "inspections_core.csv"
EXTENDED_RECORDS_CSV: Path = DATA_DIR / "inspections_extended.csv"
ADVERSARIAL_RECORDS_CSV: Path = DATA_DIR / "inspections_adversarial.csv"
ANSWER_KEY_CSV: Path = DATA_DIR / "answer_key.csv"
BIM_CONTEXT_JSON: Path = DATA_DIR / "bim_context.json"
IFC_MODEL: Path = DATA_DIR / "model" / "HKUST_GGTv3.ifc"
IDS_FILE: Path = DATA_DIR / "requirements.ids"

#: Sample record sets shipped with the project (answer_key.csv ``set`` column -> file).
SAMPLE_SETS: dict[str, Path] = {"core": CORE_RECORDS_CSV, "extended": EXTENDED_RECORDS_CSV,
                                 "adversarial": ADVERSARIAL_RECORDS_CSV}
#: Report-time settings used by the answer key for each sample set: (as_of ISO, max_age_hours).
SET_SETTINGS: dict[str, tuple[str, float | None]] = {"core": ("", None), "extended": ("2026-11-21T18:00:00", 24.0),
                                                     "adversarial": ("2026-11-21T18:00:00", 24.0)}

STOREY: str = "6/F"
MODEL_NAME: str = "HKUST_GGTv3.ifc"
PROJECT_TITLE: str = "CIVL 5220 Group 8 — HKUST GGT 6/F"

#: A record may be at most this much later than the as-of time before it is "in the future".
FUTURE_TOLERANCE: timedelta = timedelta(minutes=5)
#: Record timestamps are naive Hong Kong local time; aware timestamps are converted to it.
LOCAL_UTC_OFFSET: timedelta = timedelta(hours=8)

DEFAULT_MAX_STEPS: int = 8
DEFAULT_OPENAI_MODEL: str = "gpt-4o-mini"
DEFAULT_ANTHROPIC_MODEL: str = "claude-sonnet-5-5"
DEFAULT_LLM_TIMEOUT_S: float = 60.0
DEFAULT_LLM_MAX_TOKENS: int = 1500
#: DeepSeek thinking mode spends tokens on reasoning_content before the answer: allow more output.
DEFAULT_LLM_MAX_TOKENS_THINKING: int = 8192

DEFAULT_DEEPSEEK_MODEL: str = "deepseek-flash"
DEFAULT_DEEPSEEK_BASE_URL: str = "https://api.deepseek.com"
ENV_FILE: Path = PROJECT_ROOT / ".env"


def parse_env_text(text: str) -> dict[str, str]:
    """Tiny ``.env`` parser: ``KEY=VALUE`` lines, ``export`` prefix, quotes and ``#`` comments (no dependency)."""
    values: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        if key.startswith("export "):
            key = key[len("export "):].strip()
        value = value.strip()
        if value[:1] in ("'", '"') and value[-1:] == value[:1] and len(value) >= 2:
            value = value[1:-1]
        elif " #" in value:
            value = value.split(" #", 1)[0].rstrip()
        if key.replace("_", "").isalnum():
            values[key] = value
    return values


def env_file_values(path: Path | None = None) -> dict[str, str]:
    """Values of the git-ignored ``.env`` in the project root ({} if absent). Never logged."""
    p = Path(path) if path else ENV_FILE
    try:
        return parse_env_text(p.read_text(encoding="utf-8-sig"))
    except OSError:
        return {}


def setting(name: str, env_path: Path | None = None) -> str:
    """A configuration value: environment variable first, then ``.env``; '' if unset."""
    import os

    return os.environ.get(name) or env_file_values(env_path).get(name, "")
