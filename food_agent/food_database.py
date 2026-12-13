"""Versioned, read-only public food catalogue, separate from private user data."""
from __future__ import annotations

from collections import defaultdict
import hashlib
import json
import math
import os
from pathlib import Path
import sqlite3
import tempfile
from contextlib import closing

ROOT = Path(__file__).resolve().parents[1]
NUTRIENTS = ("kcal", "protein_g", "carbs_g", "fat_g", "sodium_mg", "fiber_g",
             "saturated_fat_g", "cholesterol_mg", "calcium_mg", "iron_mg")
CORE = NUTRIENTS[:5]


def database_path():
    return Path(os.getenv("FOOD_AGENT_FOOD_DB", str(ROOT / "data/food-data.sqlite3")))


def demo_mode():
    return os.getenv("FOOD_AGENT_CATALOG_MODE", "formal") == "demo"


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def validate_bundle(bundle):
    errors = []
    for name in ("ingredients", "recipes", "prices", "knowledge", "documents"):
        rows = bundle[name]
        key = "ingredient_id" if name == "prices" else "id"
        ids = [r[key] for r in rows]
        if len(ids) != len(set(ids)):
            errors.append(name + ": duplicate identifiers")
    ingredients = {r["id"]: r for r in bundle["ingredients"]}
    for r in ingredients.values():
        if r.get("unit") not in ("g", "ml"):
            errors.append(r["id"] + ": invalid amount unit")
        for key in NUTRIENTS:
            v = r.get(key)
            if v is not None and (not isinstance(v, (float, int)) or not math.isfinite(v) or v < 0):
                errors.append(r["id"] + ": invalid " + key)
        if r.get("status") not in ("verified", "estimated", "pending"):
            errors.append(r["id"] + ": invalid status")
        if r.get("status") != "pending" and not r.get("source_url") and not (r.get('status') == 'estimated' and r.get('estimation_method')):
            errors.append(r["id"] + ": missing source")
        if r.get("nutrition_ready") and (r.get("status") == "pending" or any(r.get(k) is None for k in CORE)):
            errors.append(r["id"] + ": incomplete nutrition marked ready")
    for recipe in bundle["recipes"]:
        seen = set()
        if not isinstance(recipe.get("servings"), (int, float)) or not math.isfinite(recipe["servings"]) or recipe["servings"] <= 0:
            errors.append(recipe["id"] + ": invalid servings")
        for item in recipe["ingredients"]:
            identity = (item["ingredient_id"], item["unit"])
            if identity in seen:
                errors.append(recipe["id"] + ": duplicate ingredient/unit")
            seen.add(identity)
            ingredient = ingredients.get(item["ingredient_id"])
            if ingredient is None:
                errors.append(recipe["id"] + ": dangling ingredient")
            elif item["unit"] != ingredient["unit"] and item.get("unit_resolution") != "unresolved":
                errors.append(recipe["id"] + ": inconsistent unit")
            if not isinstance(item["amount"], (int, float)) or not math.isfinite(item["amount"]) or item["amount"] <= 0:
                errors.append(recipe["id"] + ": invalid amount")
    for price in bundle["prices"]:
        if price["ingredient_id"] not in ingredients:
            errors.append(price["ingredient_id"] + ": dangling price")
        v = price.get("normalized_price")
        if v is not None and (not isinstance(v, (int, float)) or not math.isfinite(v) or v <= 0):
            errors.append(price["ingredient_id"] + ": invalid price")
        if price.get("cost_ready") and (v is None or price.get("normalized_unit") != ("kg" if ingredients[price["ingredient_id"]]["unit"] == "g" else "L")):
            errors.append(price["ingredient_id"] + ": invalid cost conversion")
        if price.get("cost_ready") and not price.get("source_url") and not (price.get('status') == 'estimated' and price.get('estimation_method')):
            errors.append(price["ingredient_id"] + ": missing price source")
    for a in bundle.get("aliases", []):
        if a["ingredient_id"] not in ingredients:
            errors.append(a["alias"] + ": dangling alias")
    documents = {r["id"] for r in bundle.get("documents", [])}
    for r in bundle["knowledge"]:
        if r.get("document_id") not in documents:
            errors.append(r["id"] + ": dangling document")
    if errors:
        raise ValueError("\n".join(errors))


def import_bundle(bundle, destination):
    """Validate before atomically replacing the immutable DB; failure keeps old DB."""
    validate_bundle(bundle)
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix="food-import-", suffix=".sqlite3", dir=destination.parent)
    os.close(fd)
    temporary = Path(name)
    try:
        with closing(sqlite3.connect(temporary, isolation_level=None)) as db:
            db.execute("PRAGMA foreign_keys=ON")
            db.executescript("""
                BEGIN IMMEDIATE;
                CREATE TABLE ingredients(id TEXT PRIMARY KEY, record TEXT NOT NULL);
                CREATE TABLE aliases(alias TEXT NOT NULL, ingredient_id TEXT NOT NULL REFERENCES ingredients(id), PRIMARY KEY(alias,ingredient_id));
                CREATE TABLE recipes(id TEXT PRIMARY KEY, record TEXT NOT NULL);
                CREATE TABLE recipe_ingredients(recipe_id TEXT NOT NULL REFERENCES recipes(id), ingredient_id TEXT NOT NULL REFERENCES ingredients(id), amount REAL NOT NULL CHECK(amount>0), unit TEXT NOT NULL CHECK(unit IN ('g','ml')), PRIMARY KEY(recipe_id,ingredient_id,unit));
                CREATE TABLE prices(ingredient_id TEXT PRIMARY KEY REFERENCES ingredients(id), record TEXT NOT NULL);
                CREATE TABLE price_history(id INTEGER PRIMARY KEY, record TEXT NOT NULL);
                CREATE TABLE documents(id TEXT PRIMARY KEY, record TEXT NOT NULL);
                CREATE TABLE knowledge(id TEXT PRIMARY KEY, document_id TEXT REFERENCES documents(id), record TEXT NOT NULL);
                CREATE TABLE evidence(id INTEGER PRIMARY KEY, record TEXT NOT NULL);
                CREATE TABLE metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL);
            """)
            dump = lambda r: json.dumps(r, ensure_ascii=False, allow_nan=False, sort_keys=True)
            for table in ("ingredients", "recipes", "documents"):
                db.executemany(f"INSERT INTO {table} VALUES (?,?)", [(r["id"], dump(r)) for r in bundle.get(table, [])])
            db.executemany("INSERT OR IGNORE INTO aliases VALUES (?,?)", sorted({(r["alias"], r["ingredient_id"]) for r in bundle.get("aliases", [])}))
            for r in bundle["recipes"]:
                db.executemany("INSERT INTO recipe_ingredients VALUES (?,?,?,?)", [(r["id"], i["ingredient_id"], i["amount"], i["unit"]) for i in r["ingredients"] ])
            db.executemany("INSERT INTO prices VALUES (?,?)", [(r["ingredient_id"], dump(r)) for r in bundle["prices"]])
            db.executemany("INSERT INTO knowledge VALUES (?,?,?)", [(r["id"], r["document_id"], dump(r)) for r in bundle["knowledge"]])
            for table, key in (("price_history", "price_history"), ("evidence", "evidence")):
                db.executemany(f"INSERT INTO {table}(record) VALUES (?)", [(dump(r),) for r in bundle.get(key, [])])
            manifest = dict(bundle.get("manifest", {}))
            content = {k: v for k, v in bundle.items() if k != "manifest"}
            manifest["content_sha256"] = hashlib.sha256(dump(content).encode()).hexdigest()
            db.execute("INSERT INTO metadata VALUES ('manifest',?)", (dump(manifest),))
            if db.execute("PRAGMA foreign_key_check").fetchall():
                raise ValueError("foreign key validation failed")
            db.commit()
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)


class FoodCatalog:
    def __init__(self, path=None):
        self.path = Path(path or database_path())
        if not self.path.is_file():
            raise ValueError("正式食品数据库不存在，请先运行 scripts/import_data.py；不会回退演示数值。")

    def connect(self):
        return sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True)

    def records(self, table):
        if table not in {"ingredients", "recipes", "prices", "knowledge", "documents", "evidence", "price_history"}:
            raise ValueError("unsupported catalogue table")
        with closing(self.connect()) as db:
            return [json.loads(r[0]) for r in db.execute(f"SELECT record FROM {table} ORDER BY 1")]

    def manifest(self):
        with closing(self.connect()) as db:
            return json.loads(db.execute("SELECT value FROM metadata WHERE key='manifest'").fetchone()[0])

    def resolve(self, value):
        with closing(self.connect()) as db:
            if db.execute("SELECT 1 FROM ingredients WHERE id=?", (value,)).fetchone():
                return value
            matches = [r[0] for r in db.execute("SELECT ingredient_id FROM aliases WHERE alias=?", (value,))]
        if len(matches) != 1:
            raise ValueError("食材标识不存在或存在歧义，请重新选择：" + value)
        return matches[0]

    def recipe_candidates(self, ingredient_ids, limit=24, query=""):
        allowed = set(ingredient_ids)
        rows = [r for r in self.records("recipes") if r.get("planning_ready") and
                {i["ingredient_id"] for i in r["ingredients"]} <= allowed]
        def rank(row):
            name = row.get("name", "")
            matches = sum(name[index:index+2] in query for index in range(max(0, len(name)-1))) if query else 0
            return (-matches, not row.get("nutrition_ready"), row.get("prep_minutes", 480), row["id"])
        ranked = sorted(rows, key=rank)
        if limit <= 0:
            return []
        # Match a requested name first, then vary major ingredients instead of
        # always returning the same fastest, fully priced demonstration dishes.
        matched = [r for r in ranked if query and any(r['name'][i:i+2] in query for i in range(max(0,len(r['name'])-1)))]
        result = matched[:limit]
        picked = {r['id'] for r in result}
        buckets = defaultdict(list)
        for r in ranked:
            if r['id'] in picked:
                continue
            major = max(r['ingredients'], key=lambda i:i['amount'])['ingredient_id'] if r['ingredients'] else ''
            buckets[major].append(r)
        for records in buckets.values():
            records.sort(key=lambda r:hashlib.sha256((query+r['id']).encode()).hexdigest())
        keys = sorted(buckets, key=lambda k:hashlib.sha256((query+k).encode()).hexdigest())
        while keys and len(result) < limit:
            for key in list(keys):
                result.append(buckets[key].pop(0))
                if not buckets[key]:
                    keys.remove(key)
                if len(result) >= limit:
                    break
        return result

    def estimate(self, items, overrides=None):
        records = {r["id"]: r for r in self.records("ingredients")}
        prices = {r["ingredient_id"]: r for r in self.records("prices")}
        for key, food in (overrides or {}).items():
            original = records.get(key, {})
            records[key] = {**original, 'id':key, 'unit':food.amount_unit, 'status':food.status,
                **dict(zip(NUTRIENTS[:4],food.nutrition)), 'sodium_mg':food.sodium_mg,
                'source_url':food.source}
            prices[key] = {'ingredient_id':key,'cost_ready':food.price is not None,
                'normalized_price':food.price,'source_url':food.source}
        sums = {k: 0.0 for k in NUTRIENTS}
        missing = defaultdict(list)
        cost, missing_prices, sources = 0.0, [], set()
        for item in items:
            value = item['ingredient_id']
            key = value if overrides and value in overrides else self.resolve(value)
            amount = item["quantity"]
            if not math.isfinite(amount) or amount <= 0:
                raise ValueError("用量须为有限正数")
            r = records[key]
            if item.get("unit", r["unit"]) != r["unit"]:
                raise ValueError("单位与规范基准不符，需提供可追溯密度换算：" + key)
            sources.add(r.get("source_url", ""))
            for nutrient in NUTRIENTS:
                if r.get(nutrient) is None or r.get("status") == "pending":
                    missing[nutrient].append(key)
                else:
                    sums[nutrient] += r[nutrient] * amount / 100
            p = prices.get(key)
            if not p or not p.get("cost_ready"):
                missing_prices.append(key)
            else:
                sources.add(p.get("source_url", ""))
                cost += p["normalized_price"] * amount / 1000
        return {"nutrients": {k: None if missing[k] else round(v, 3) for k, v in sums.items()},
                "missing_nutrients": {k: sorted(set(v)) for k, v in missing.items() if v},
                "cost": None if missing_prices else round(cost, 2),
                "missing_prices": sorted(set(missing_prices)), "sources": sorted(sources),
                "data_version": self.manifest()["version"]}
