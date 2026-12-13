"""Collect public source pages, with bounded concurrency and reusable snapshots.

Never bypass authentication/challenges. A successful HTTP response is not evidence
of a verified record: semantic review is performed by integrate_food_data.py.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import csv
import urllib.request
import urllib.error

ROOT = Path(__file__).resolve().parents[1]


def collect(groups=("nutrition", "recipes", "prices", "knowledge")):
    raw = ROOT / "data/raw/submissions"
    urls = {}
    if "nutrition" in groups:
        for who in ("nutrition", "recipes"):
            with (raw / who / "data/source/ingredients.csv").open(encoding="utf-8-sig") as f:
                for r in csv.DictReader(f):
                    if r.get("source_url"):
                        urls[("nutrition", r["source_url"])] = True
        for source_id in (1406, 1367, 602, 1450, 453):
            urls[("nutrition", f"https://nlc.chinanutri.cn/fq/foodinfo/{source_id}.html")] = True
    if "recipes" in groups:
        for r in json.loads((raw / "recipes/data/source/recipes.json").read_text(encoding="utf-8-sig")):
            if r.get("source_url"):
                urls[("recipes", r["source_url"])] = True
    if "prices" in groups:
        for contributor in ("nutrition", "prices-knowledge"):
            with (raw / contributor / "data/source/prices.csv").open(encoding="utf-8-sig") as f:
                for r in csv.DictReader(f):
                    if r.get("source_url"):
                        urls[("prices", r["source_url"])] = True
    if "knowledge" in groups:
        for r in json.loads((raw / "prices-knowledge/data/source/knowledge.json").read_text(encoding="utf-8-sig")):
            urls[("knowledge", r["url"])] = True
    def fetch(pair):
        group, url = pair
        folder = ROOT / "data/evidence" / group
        folder.mkdir(parents=True, exist_ok=True)
        key = hashlib.sha256(url.encode()).hexdigest()
        path, meta = folder / (key + ".html"), folder / (key + ".json")
        if meta.exists():
            return json.loads(meta.read_text(encoding="utf-8"))
        record = {"url": url, "retrieved_at": datetime.now(timezone.utc).isoformat(),
                  "path": path.relative_to(ROOT).as_posix()}
        try:
            request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Food course source audit)"})
            with urllib.request.urlopen(request, timeout=22) as response:
                body = response.read(4_000_001)
                if len(body) > 4_000_000:
                    raise ValueError("page exceeds audit size limit")
                path.write_bytes(body)
                record.update(http_status=response.status, final_url=response.url,
                              charset=response.headers.get_content_charset() or "utf-8",
                              sha256=hashlib.sha256(body).hexdigest())
        except Exception as exc:
            record.update(error=type(exc).__name__, http_status=getattr(exc, "code", None))
        meta.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
        return record
    with ThreadPoolExecutor(max_workers=6) as executor:
        records = list(executor.map(fetch, urls))
    print(json.dumps({"pages": len(records), "downloaded": sum("sha256" in r for r in records)}, ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--groups", nargs="+", default=["nutrition", "recipes", "prices", "knowledge"])
    collect(parser.parse_args().groups)
