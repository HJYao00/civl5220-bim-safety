"""Score the eight prelabelled Table 9 records using the unmodified rule pipeline."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from bimsafe import bimctx, config
from bimsafe.checklist import load_checklist
from bimsafe.evaluation import evaluate, write_outputs
from bimsafe.registry import load_registry


def main():
    data = config.DATA_DIR / "holdout"
    results = evaluate({"holdout": data / "records.csv"}, data / "key.csv",
                       load_registry(config.REGISTRY_CSV), load_checklist(config.CHECKLIST_JSON),
                       bimctx.load_context())
    write_outputs(results, config.OUTPUTS_DIR / "holdout")
    print(f"{sum(c.all_fields_ok for c in results.cases)}/{len(results.cases)} matched all six fields")


if __name__ == "__main__":
    main()
