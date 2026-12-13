"""Rebuild the food catalogue from the reviewed source bundle (no user DB access)."""
import argparse
import json
from pathlib import Path
import sys
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from food_agent.food_database import import_bundle, database_path

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, default=ROOT / "data/source/bundle.json")
    parser.add_argument("--database", type=Path, default=database_path())
    args = parser.parse_args()
    bundle = json.loads(args.source.read_text(encoding="utf-8"))
    import_bundle(bundle, args.database)
    print(json.dumps({"database": str(args.database), "version": bundle["manifest"]["version"], "counts": bundle["manifest"]["counts"]}, ensure_ascii=False))
