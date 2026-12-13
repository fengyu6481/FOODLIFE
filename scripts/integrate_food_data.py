"""Reconcile immutable contributor inputs and preserved public source evidence.

No network access. Re-running produces the same bundle from the same inputs.
Unresolved provenance is retained as a gap, never filled with model numbers.
"""
from collections import Counter, defaultdict
import csv
import hashlib
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from food_agent.food_database import CORE, NUTRIENTS, validate_bundle
from food_source_utils import cached, nutrition_page, plain, rows

RAW = ROOT / "data/raw/submissions"
OUT = ROOT / "data/source"
VERSION = "food-2026-10-28-v2"
# Reviewed identity mappings; not a blanket spelling or fuzzy-name replacement.
MAPPING = {
    "milk-tofu": "cheese", "spring-onion": "coriander", "job-s-tears": "coix-seed",
    "flower-roll": "huajuan", "ketchup": "tomato-sauce", "bean-sprouts": "mung-bean-sprout",
    "sweet-bean-sauce": "sweet-bean-paste", "black-sesame": "sesame-black",
    "you-mai-cai": "oily-lettuce", "tong-hao": "garland-chrysanthemum",
    "green-bean-siji": "kidney-bean", "celtuce": "lettuce-stem",
    "napa-cabbage": "chinese-cabbage", "radish": "white-radish", "pig-trotter": "pork-trotter",
    "bitter-melon": "bitter-gourd", "suan-cai": "pickled-cabbage",
    "snow-fungus": "tremella",
}
# These require their own entries, not unrelated foods used as substitutes.
SUPPLEMENTS = {"beer": 1406, "cola": 1367, "king-oyster-mushroom": 602,
               "rock-sugar": 1450, "choy-sum": 453}
# Identity review is separate from numeric provenance. These are specific foods
# and states, so missing nutrition may be supplemented at runtime. Ambiguous
# composite fillings, generic fish and variable ready meals remain candidates.
IDENTITY_REVIEW = {
    "brown-rice": [], "quinoa": [], "purple-sweet-potato": [],
    "glutinous-rice-flour": [], "black-pepper": [], "star-anise": [],
    "pickled-cowpea": [], "preserved-vegetable": [],
    "noodle-cooked": ["麸质", "鸡蛋"], "wonton-wrapper": ["麸质", "鸡蛋"],
    "baiji-mo": ["麸质"], "wheat-bread": ["麸质", "鸡蛋", "乳制品", "大豆"],
    "miso": ["大豆", "麸质"], "oyster-sauce": ["贝类", "海鲜", "大豆", "麸质"],
    "baking-powder": ["麸质"], "rice-powder": ["麸质", "大豆"],
    "tart-shell": ["麸质", "乳制品", "鸡蛋", "大豆"],
    "shou-zhuabing": ["麸质", "乳制品", "鸡蛋", "大豆"],
    "curry": ["麸质", "乳制品", "大豆", "芥末"],
    "orleans-seasoning": ["麸质", "乳制品", "大豆"],
    "liangpi": ["麸质"], "salmon": ["鱼类", "海鲜"],
}
LEGACY = {"大米": "rice-dry", "燕麦": "oatmeal", "小米": "millet", "藜麦": "quinoa",
          "意大利面": "pasta", "面条": "noodle-dry", "全麦面包": "wheat-bread",
          "土豆": "potato", "红薯": "sweet-potato", "玉米": "corn", "鸡胸肉": "chicken-breast",
          "鸡腿肉": "chicken-thigh", "牛肉": "beef-lean", "鸡蛋": "egg", "豆腐": "tofu-firm",
          "黄豆": "soybean-dry", "虾皮": "dried-shrimp", "鲈鱼": "sea-bass",
          "牛奶": "milk-whole", "酸奶": "yogurt", "西兰花": "broccoli", "番茄": "tomato",
          "洋葱": "onion", "胡萝卜": "carrot", "生菜": "lettuce", "黄瓜": "cucumber",
          "菠菜": "spinach", "青菜": "bok-choy", "蘑菇": "mushroom-fresh", "香蕉": "banana",
          "苹果": "apple", "紫菜": "seaweed", "橄榄油": "oil-olive", "盐": "salt"}


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def read_csv(path):
    with Path(path).open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def jsonl(path):
    return [json.loads(s) for s in Path(path).read_text(encoding="utf-8-sig").splitlines() if s.strip()] if Path(path).exists() else []


def number(value):
    return None if value in (None, "") else float(value)


def dump(path, value):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def csv_out(path, records, fields=None):
    fields = fields or list(dict.fromkeys(k for r in records for k in r))
    with Path(path).open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        for r in records:
            writer.writerow({k: json.dumps(v, ensure_ascii=False) if isinstance(v, (list, dict)) else v for k, v in r.items()})


def group(category, name):
    if category in ("谷物", "薯类", "烘焙"):
        return "主食"
    if category in ("肉类", "水产", "豆制品") or "蛋" in name and category == "蛋奶":
        return "蛋白质"
    if category in ("蔬菜", "菌藻"):
        return "蔬菜"
    return category if category in ("水果", "蛋奶", "调料") else "补充"


def allergens(r):
    text = r["name"] + " " + r["id"]
    found = set()
    for words, tag in [("虾蟹", "甲壳类"), ("贝蛤蛎蛏蚬蚌", "贝类"), ("鱿墨鱼", "软体动物"),
                       ("奶乳酪油脂", "乳制品"), ("蛋", "鸡蛋"), ("麦面馒饺馄饨", "麸质"),
                       ("花生", "花生"), ("芝麻", "芝麻"), ("核桃杏仁腰果松子榛开心果", "坚果")]:
        if tag == "乳制品":
            match = r["category"] == "蛋奶" and any(x in text for x in ("奶", "乳", "酪")) or r["id"] in ("butter", "cream")
        elif tag == "坚果":
            match = r["category"] == "坚果" and r["id"] not in ("sesame-black", "sesame-white", "sunflower-seed")
        elif tag == "甲壳类":
            match = any(x in text for x in words)
        elif tag == "鸡蛋":
            match = r["category"] == "蛋奶" and "蛋" in text
        elif tag == "花生":
            match = "花生" in text
        elif tag == "芝麻":
            match = "芝麻" in text or r["id"] == "sesame-oil"
        elif tag == "麸质":
            match = any(x in text for x in ("麦", "面", "馒", "饺", "馄饨"))
        elif tag == "软体动物":
            match = any(x in text for x in ("鱿鱼", "墨鱼"))
        else:
            match = any(x in text for x in words)
        if match:
            found.add(tag)
    if r["category"] == "水产":
        found.add("海鲜")
        if not found.intersection({"甲壳类", "贝类", "软体动物"}):
            found.add("鱼类")
    if r["category"] == "豆制品" and any(x in text for x in ("豆腐", "黄豆", "大豆", "豆浆", "腐竹", "千张", "豆皮", "素鸡", "豆奶")):
        found.add("大豆")
    if any(x in text for x in ('黄豆','大豆','毛豆','豆油')):
        found.add('大豆')
    return sorted(found)


def integrate():
    OUT.mkdir(parents=True, exist_ok=True)
    evidence, corrections = [], []
    ingredients = {r["id"]: r for r in read_csv(RAW / "nutrition/data/source/ingredients.csv")}
    recipe_ingredients = read_csv(RAW / "recipes/data/source/ingredients.csv")
    for r in recipe_ingredients:
        if r["id"] not in ingredients and r["id"] not in MAPPING:
            # Candidate numbers without a verifiable item source are not restored.
            ingredients[r["id"]] = {**r, **{k: None for k in NUTRIENTS}, "status": "pending",
                                      "integration_note": "菜谱新增原料；须补条目级营养证据，未采用候选无充分依据数值"}
    for key, source_id in SUPPLEMENTS.items():
        ingredients[key]["source_url"] = f"https://nlc.chinanutri.cn/fq/foodinfo/{source_id}.html"
        ingredients[key]["status"] = "estimated"
    for r in ingredients.values():
        r["aliases"] = [s for s in (r.get("aliases") or "").split("|") if s]
        old_name = r["name"]
        meta, text = cached("nutrition", r.get("source_url", ""))
        title, values = nutrition_page(text)
        available = bool(re.search(r"每\s*100\s*克", plain(text))) and bool(values)
        r["source_review"] = "parsed_official_item" if available else "unavailable_or_not_item"
        if available:
            if r["status"] == "pending" and r["id"] not in {"pickled-cowpea", "tea-leaves", "wonton", "black-pepper", "salmon"}:
                r["status"] = "estimated"
            r["source_title"] = title + "｜中国食物成分表（查询平台）"
            r["source_retrieved_at"] = meta["retrieved_at"]
            r["source_identity"] = title
            if r["unit"] != "g":
                corrections.append({"dataset": "ingredients", "id": r["id"], "field": "unit", "before": r["unit"], "after": "g", "reason": "官方原文营养成分每100克；取消无密度依据的100ml标注"})
            r["unit"], r["edible_basis"] = "g", "100g edible"
            for field in NUTRIENTS:
                value = values.get(field, {"raw": "", "value": None})
                converted = value["value"]
                method = "来源原值；0保留为0，未测/未检出/空白保留未知"
                if field == "kcal" and converted is not None and value.get("unit") == "kJ":
                    converted = round(converted / 4.184, 3)
                    method = "kJ / 4.184 → kcal"
                if field == "saturated_fat_g":
                    value = values.get("sfa_percent", {"raw": "", "value": None})
                    converted = None if value["value"] is None or r.get("fat_g") is None else round(r["fat_g"] * value["value"] / 100, 3)
                    method = "总脂肪 × 饱和脂肪酸占总脂肪酸比例；近似估算，不是直接测定"
                before = number(r.get(field))
                r[field] = converted
                if converted != before:
                    corrections.append({"dataset": "ingredients", "id": r["id"], "field": field, "before": before, "after": converted, "reason": method})
                evidence.append({"dataset": "ingredients", "record_id": r["id"], "field": field,
                    "source_url": r["source_url"], "source_title": title, "retrieved_at": meta["retrieved_at"],
                    "snapshot": meta["path"], "sha256": meta["sha256"], "original_value": value["raw"],
                    "original_unit": value.get("unit"), "basis": "每100克可食部", "value": converted,
                    "status": "estimated" if field == "saturated_fat_g" and converted is not None else "verified" if converted is not None else "unknown",
                    "method": method, "missing_reason": ("trace" if value["raw"] == "Tr" else "not_detected_or_unreported" if value["raw"] in ("—", "-", "未检出") else "missing") if converted is None else ""})
            r["edible_percent"] = values.get("edible_percent", {}).get("value")
            if r["id"] in SUPPLEMENTS:
                r["name"] = title
            if r["id"] == "salmon":
                r["name"] = title
                r["status"] = "pending"
                r["integration_note"] = "来源身份为具体鲑鱼条目；不得当大西洋鲑或通用三文鱼，旧别名不自动绑定"
                r["aliases"] = []
            if r["id"] == "bacon":
                r["name"] = title + "（非西式培根通用值）"
                r["status"] = "estimated"
            if r["id"] == "green-pea":
                r["name"] = title
                r["integration_note"] = "只按实际来源身份显示，不再混用豌豆与毛豆"
                r["aliases"] = []
            if r["id"] in {"pickled-cowpea", "tea-leaves", "wonton", "black-pepper"}:
                r["status"] = "pending"
                r["integration_note"] = "来源身份或加工状态不能直接对应提交定义，数值仅候选，不进入计算"
            if r["id"] == "shrimp":
                r["name"] = title + "（可食部，非净虾仁商品）"
                r["aliases"] = [title]
            r["source_basis"] = {"amount": 100, "unit": "g", "portion": "edible"}
            r["license_note"] = "来源平台声明未经许可不得商业使用；本包用于课程审查，发布前核对授权"
        else:
            r["status"] = "pending"
            for field in NUTRIENTS:
                r[field] = None
        r["group"] = group(r["category"], r["name"])
        r["allergens"] = allergens(r)
        r["identity_reviewed"] = r["status"] != "pending" or r["id"] in IDENTITY_REVIEW
        if r["id"] in IDENTITY_REVIEW:
            r["allergens"] = sorted(set(r["allergens"]) | set(IDENTITY_REVIEW[r["id"]]))
            r["identity_review_note"] = "名称及加工状态可识别；数字来源待补，禁止采用错配候选值；复合/面制品保守列可能过敏原，品牌标签优先"
        r["allergen_basis"] = "按明确食材类别保守标记；复合加工品仍须核对实际包装，不保证无交叉接触"
        r["nutrition_ready"] = r["status"] != "pending" and all(r.get(k) is not None for k in CORE)
        if old_name != r["name"]:
            corrections.append({"dataset": "ingredients", "id": r["id"], "field": "name", "before": old_name, "after": r["name"], "reason": "按实际来源身份纠正显示"})

    # Rebuild market prices from the submitted source tables, not contributor IDs.
    market_map = {"白萝卜": "white-radish", "菠菜": "spinach", "菜花": "cauliflower", "大白菜": "chinese-cabbage",
        "大葱": "scallion", "大蒜": "garlic", "地瓜": "sweet-potato", "冬瓜": "winter-melon", "豆角": "green-bean",
        "黑芝麻": "sesame-black", "红果": "hawthorn", "胡萝卜": "carrot", "黄豆芽": "soybean-sprout",
        "黄瓜": "cucumber", "茴香苗": "fennel", "尖椒": "hot-pepper", "金针菇": "enoki", "韭菜": "chive",
        "卷心菜": "cabbage", "苦瓜": "bitter-gourd", "莲藕": "lotus-root", "绿豆芽": "mung-bean-sprout",
        "南瓜": "pumpkin", "平菇": "oyster-mushroom", "茄子": "eggplant", "芹菜": "celery", "青萝卜": "green-radish",
        "山药": "yam", "生菜": "lettuce", "生姜": "ginger", "柿椒": "bell-pepper", "双孢菇": "mushroom-fresh",
        "丝瓜": "loofah", "蒜薹": "garlic-scape", "土豆": "potato", "莴苣": "lettuce-stem",
        "西红柿": "tomato", "西葫芦": "zucchini", "西兰花": "broccoli", "香菜": "coriander",
        "香菇": "shiitake-fresh", "小白菜": "bok-choy", "杏鲍菇": "king-oyster-mushroom",
        "油菜": "rapeseed-greens", "油麦菜": "oily-lettuce", "芋头": "taro", "圆葱": "onion"}
    candidates = []
    for who in ("nutrition", "prices-knowledge"):
        for r in read_csv(RAW / who / "data/source/prices.csv"):
            r["price"], r["price_per_kg"] = number(r["price"]), number(r["price_per_kg"])
            r.update(cost_ready=False, normalized_price=None, normalized_unit=None, contributor=who,
                     review_note="原提交候选；未核实身份、数值或换算，不进入完整成本计算")
            candidates.append(r)
    submitted_evidence = {r.get("record_id"): r for r in jsonl(RAW / "prices-knowledge/data/source/metadata/price-evidence.jsonl")}
    contributor_rows = {r["ingredient_id"]: r for r in read_csv(RAW / "prices-knowledge/data/source/prices.csv")}
    monthly_keys = ("tofu-soft", "tofu-firm", "milk-whole", "soy-sauce", "salt", "oil-rapeseed")
    for key in monthly_keys:
        evidence_row, original = submitted_evidence.get(key), contributor_rows.get(key)
        if not evidence_row or not original or evidence_row.get("status") != "estimated":
            continue
        value = number(evidence_row.get("converted_price"))
        unit = evidence_row.get("converted_unit")
        if not value or unit not in ("元/kg", "元/L"):
            continue
        price_meta, price_text = cached("prices", evidence_row["source_url"])
        if not price_text:
            continue
        latest = re.search(r"(\d{2})-01-(\d{4})达([\d.]+)人民币/([^，。]+)", plain(price_text))
        if not latest:
            continue
        month = f"{latest.group(2)}-{latest.group(1)}"
        observed_value = float(latest.group(3))
        observed_unit = latest.group(4)
        if key in ("tofu-soft", "tofu-firm") and "500克" in observed_unit:
            value, unit, package = observed_value * 2, "元/kg", "无包装豆腐；36城均价未区分南北豆腐"
        elif key == "milk-whole" and "盒" in observed_unit and "250ml" in plain(price_text):
            value, unit, package = observed_value * 4, "元/L", "盒装250ml"
        elif key == "soy-sauce" and "瓶" in observed_unit and "500ml" in plain(price_text):
            value, unit, package = observed_value * 2, "元/L", "瓶装500ml"
        elif key == "oil-rapeseed" and "5升" in observed_unit:
            value, unit, package = observed_value / 5, "元/L", "桶装5L"
        elif key == "salt" and "袋" in observed_unit:
            value, unit, package = observed_value, "包装", "袋装；净含量未从来源确认"
        else:
            continue
        candidates.append({"ingredient_id": key, "region": evidence_row.get("region", "全国/36城均价"),
            "market_type": evidence_row.get("market_type", "retail"), "package_name": package,
            "price": value, "currency": "CNY", "unit": {"元/kg": "kg", "元/L": "L", "包装": "package"}[unit],
            "price_per_kg": value if unit != "包装" else None, "observed_at": month, "date_precision": "month",
            "source_url": evidence_row["source_url"], "status": "estimated", "cost_ready": evidence_row.get("cost_ready", False),
            "review_note": evidence_row.get("notes", "36城月度均价；非济南实时价") + f"；按页面当前值 {latest.group(3)} 元/{observed_unit} 归一，原材料提交日期/数值以页面记录为准",
            "submission_evidence_id": key, "snapshot": price_meta.get("path"), "sha256": price_meta.get("sha256"),
            "original_price": observed_value, "original_unit": "元/" + observed_unit,
            "conversion_method": "从保存页面解析最新月值并按页面所示净含量换算；不进行g/ml密度换算"})
    table_folder = RAW / "prices-knowledge/data/source/evidence"
    for path in sorted(table_folder.glob("*kuangshan*.html")):
        text = path.read_text(encoding="utf-8")
        if "单位：元/kg" not in plain(text) or "最新发布时间：2026/10/26" not in plain(text):
            raise ValueError("market snapshot date or unit missing")
        for cells in rows(text):
            if len(cells) != 5 or cells[0] not in market_map or cells[1] not in ("", "元/kg"):
                continue
            key = market_map[cells[0]]
            r = {"ingredient_id": key, "region": "济南", "market_type": "wholesale", "package_name": cells[0],
                "price": float(cells[4]), "currency": "CNY", "unit": "kg", "price_per_kg": float(cells[4]),
                "observed_at": "2026-10-26", "date_precision": "day", "source_url": "https://www.sdksncp.com/Price.aspx",
                "status": "observed", "cost_ready": True, "snapshot": path.relative_to(ROOT).as_posix(),
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "review_note": "匹配来源表品种均价；批发后备，非家庭零售实测"}
            candidates.append(r)
    # Direct Jinan retail reports have explicit commodity identity and units.
    retail_url = "http://fzdh.chinadevelopment.com.cn/jgdkjgfw/2026/1016/2019979.shtml"
    meta, text = cached("prices", retail_url)
    clean = plain(text)
    retail_values = {"flour": (2.10, "标准粉"), "rice-dry": (2.72, "粳米"), "millet": (5.78, "小米"),
                     "pork-lean": (12.16, "精瘦肉"), "pork-belly": (10.83, "五花肉"), "egg": (4.39, "鸡蛋"),
                     "spinach": (2.00, "菠菜"), "green-radish": (1.43, "青萝卜"), "watermelon": (2.17, "西瓜"),
                     "hot-pepper": (2.01, "尖椒")}
    for key, (value, label) in retail_values.items():
        if label not in clean or not re.search(r"(?<!\d)" + f"{value:.2f}" + r"元/斤", clean):
            continue
        candidates.append({"ingredient_id": key, "region": "济南", "market_type": "retail", "package_name": label,
            "price": value*2, "currency": "CNY", "unit": "kg", "price_per_kg": value*2,
            "observed_at": "2026-10-15", "date_precision": "day", "source_url": retail_url,
            "status": "observed", "cost_ready": True, "snapshot": meta["path"], "sha256": meta["sha256"],
            "review_note": "正文对应品种元/斤×2；较旧零售价，保留真实报价日"})
    for r in candidates:
        key = r["ingredient_id"] = MAPPING.get(r["ingredient_id"], r["ingredient_id"])
        if key not in ingredients:
            r["cost_ready"] = False
        if key in ingredients and r.get("cost_ready") and ingredients[key]["unit"] == "g" and r.get("unit") == "L":
            r["cost_ready"] = False
            r["review_note"] += "；体积报价换算质量需商品密度，仍保留为候选"
        if key in ingredients and r.get("cost_ready") and ingredients[key]["unit"] == "ml" and r.get("unit") == "kg":
            r["cost_ready"] = False
            r["review_note"] += "；质量报价换算体积需来源密度，未假设密度"
        if r["cost_ready"]:
            edible = ingredients[key].get("edible_percent")
            if edible is None or edible <= 0:
                r["cost_ready"] = False
                r["review_note"] += "；可食部购买量换算缺依据"
            else:
                r["normalized_unit"] = "kg" if ingredients[key]["unit"] == "g" else "L"
                base_price = r["price_per_kg"]
                if ingredients[key]["unit"] == "g" and r.get("unit") == "package":
                    grams = number(re.search(r"(\d+(?:\.\d+)?)\s*g", r.get("package_name", "")).group(1)) if re.search(r"(\d+(?:\.\d+)?)\s*g", r.get("package_name", "")) else None
                    base_price = r["price"] * 1000 / grams if grams else None
                    if base_price is None:
                        r["cost_ready"] = False
                        continue
                if ingredients[key]["unit"] == "ml" and r.get("unit") == "package":
                    base_price = r["price"] * 4 if r.get("package_name") == "盒装250ml" else None
                    if base_price is None:
                        r["cost_ready"] = False
                        continue
                r["normalized_price"] = round(base_price / (edible/100), 6) if base_price is not None else None
                if r["normalized_price"] is None:
                    r["cost_ready"] = False
                    continue
                r["edible_percent"] = edible
                r["conversion_method"] = "商品元/kg ÷ 同身份官方食部比例；按典型可食率估算，实际损耗会变化"
                if edible != 100:
                    r["status"] = "estimated"
                if r.get("unit") == "package" and r.get("package_name") == "盒装250ml":
                    r["conversion_method"] = "月均盒价×4盒/L；记录原包装与月份，不作g/ml换算"
                    r["normalized_unit"] = "L"
                elif r.get("unit") == "package" and re.search(r"(\d+(?:\.\d+)?)\s*g", r.get("package_name", "")):
                    r["conversion_method"] = "包装价÷标注净含量；记录原包装规格"
                r["selection_reason"] = "可追溯且身份/单位匹配；优先采用规格明确的近期零售或市场均价，缺少零售时使用明确标记的批发/后备报价"
    by_id = defaultdict(list)
    for r in candidates:
        if r["ingredient_id"] in ingredients:
            by_id[r["ingredient_id"]].append(r)
    prices = []
    for key, rs in by_id.items():
        ranked = sorted(rs, key=lambda r: (r["cost_ready"], bool(r.get("snapshot")),
            r.get("market_type") == "retail", r["observed_at"], r.get("contributor") == "prices-knowledge"), reverse=True)
        chosen = dict(ranked[0])
        chosen["stale"] = chosen["observed_at"] < "2026-10-21"
        prices.append(chosen)

    recipe_evidence = {r["record_id"]: r for r in jsonl(RAW / "recipes/data/source/metadata/recipe-evidence.jsonl")}
    recipes = load(RAW / "recipes/data/source/recipes.json")
    price_ids = {p["ingredient_id"] for p in prices if p["cost_ready"]}
    for r in recipes:
        m = recipe_evidence.get(r["id"], {})
        issues = []
        meta, text = cached("recipes", r.get("source_url", ""))
        source_text = plain(text)
        r["source_review"] = "page_available" if len(source_text) > 200 and "用料" in source_text else "unavailable_or_challenge"
        if r["source_review"] != "page_available":
            issues.append("本次未取得可核验配方正文；保留提交证据，不声称独立验证")
        if r["status"] == "verified":
            r["status"] = "estimated"
        r["calculation_basis"] = "按整份配方原料可食部加总÷servings；非成品实测，不自动计烹调保留率"
        r["standardization"] = m.get("standardization", "")
        if "原库配方保留" in r["standardization"] or "未单独引用" in r["standardization"]:
            issues.append("修改配方：部分调料与原方有差异，不宣称忠实复现")
            r["recipe_variant"] = "modified"
        for item in r["ingredients"]:
            old_id = item["ingredient_id"]
            item["ingredient_id"] = key = MAPPING.get(old_id, old_id)
            if old_id != key:
                corrections.append({"dataset": "recipes", "id": r["id"], "before": old_id, "after": key, "reason": "审核后的同身份ID迁移"})
            target_unit = ingredients[key]["unit"]
            if item["unit"] != target_unit:
                # The oatmeal record explicitly cites milk 250 g in its evidence.
                if r["id"] == "recipe-oatmeal-milk" and key == "milk-whole" and item["amount"] == 250 and "250g" in m.get("standardization", ""):
                    item["unit"] = "g"
                    corrections.append({"dataset": "recipes", "id": r["id"], "field": key+".unit", "before": "ml", "after": "g", "reason": "原方及已交证据明确250g；修正转录错误，不是密度换算"})
                else:
                    item["unit_resolution"] = "unresolved"
                    issues.append(key + "：配方单位与来源基准不一致，缺密度/原始克数证据")
            if not ingredients[key]["nutrition_ready"]:
                issues.append(key + "：营养待补或身份未完成核验")
            if key == "shrimp":
                item["identity_resolution"] = "unresolved"
                issues.append("净虾仁配方不能静默绑定整虾条目，等待净虾仁身份及证据")
            if key == "green-pea" and "毛豆" not in r["name"]:
                item["identity_resolution"] = "unresolved"
                issues.append("青豆配方与毛豆来源身份不确定，不自动替换豌豆")
            if key in {"green-pea", "edamame"} and "带荚" in r["standardization"]:
                edible = ingredients[key].get("edible_percent")
                if edible:
                    item["original_purchase_amount"] = item["amount"]
                    item["amount"] *= edible / 100
                    item["conversion_method"] = "提交带荚购买重×同身份来源可食率，典型可食部估算"
        # Merge only duplicate references to the exact same canonical food/unit.
        merged = {}
        for item in r["ingredients"]:
            key = (item["ingredient_id"], item["unit"])
            if key in merged:
                merged[key]["amount"] += item["amount"]
            else:
                merged[key] = item
        r["ingredients"] = list(merged.values())
        r["nutrition_ready"] = all(ingredients[i["ingredient_id"]]["nutrition_ready"] and not i.get("unit_resolution") and not i.get("identity_resolution") for i in r["ingredients"])
        r["cost_ready"] = all(i["ingredient_id"] in price_ids and not i.get("unit_resolution") and not i.get("identity_resolution") for i in r["ingredients"])
        r["review_issues"] = issues
        # A recipe can be proposed when its ingredient identities and quantities
        # are usable. Cost/nutrition readiness controls audit completeness, not
        # whether the model may offer the dish.
        r["planning_ready"] = r["status"] != "pending" and all(not i.get("identity_resolution") and not i.get("unit_resolution") for i in r["ingredients"])
        evidence.append({"dataset": "recipes", **m, "record_id": r["id"], "integration_review": issues,
                         "source_snapshot": meta.get("path"), "source_sha256": meta.get("sha256")})

    knowledge, documents = [], {}
    knowledge_meta = jsonl(RAW / "prices-knowledge/data/source/metadata/knowledge-evidence.jsonl")
    known = load(RAW / "prices-knowledge/data/source/knowledge.json")
    for r in known:
        # Reprints and summaries of the same guide share a document identity.
        doc_key = "cn-dietary-guidelines-2022" if r["id"] in ("kr-01", "kr-02", "kr-14") else r["id"]
        documents.setdefault(doc_key, {"id": doc_key, "title": r["title"], "url": r["url"], "source_org": r.get("source_org", "")})
        parts = [s.strip() for s in r["passage"].split("\n\n") if s.strip()]
        meta, text = cached("knowledge", r["url"])
        content = re.sub(r"\s+", "", plain(text))
        for index, passage in enumerate(parts):
            item_id = r["id"] + "-" + str(index)
            extra = next((m for m in knowledge_meta if m["record_id"] == item_id), {})
            literal = re.sub(r"\s+", "", passage) in content
            item = {"id": item_id, "document_id": doc_key, "title": r["title"], "url": r["url"], "passage": passage,
                "published_at": r.get("published_at"), "source_org": r.get("source_org", ""),
                "target_population": r.get("target_population", ""), "topics": extra.get("topics", r.get("topics", [])),
                "age_range": extra.get("age_range", ""), "exclusions": "；".join(s for s in [extra.get("exclusions", ""), r.get("child_note", ""), r.get("audience_note", "")] if s),
                "section": extra.get("section"), "retrieved_at": meta.get("retrieved_at", r.get("retrieved_at", "2026-10-21")),
                "source_version": meta.get("sha256", r.get("source_version", "")), "kind": "local", "full_text": False,
                "license_note": r.get("license_note", "仅引用必要片段，权利归原作者"),
                "status": "verified" if literal else "estimated"}
            knowledge.append(item)
            evidence.append({"dataset": "knowledge", "record_id": item_id, "document_id": doc_key,
                             "source_url": r["url"], "snapshot": meta.get("path"), "sha256": meta.get("sha256"),
                             "literal_excerpt_match": literal, "review_note": "未逐字匹配的摘要保留估算/转述状态，不宣称原文摘录"})
    additions = ROOT / "data/review/knowledge-additions.json"
    if additions.exists():
        for doc in load(additions):
            documents[doc["id"]] = {k: v for k, v in doc.items() if k != "excerpts"}
            meta, text = cached("knowledge", doc["url"])
            source = plain(text)
            for index, excerpt in enumerate(doc["excerpts"]):
                if re.sub(r"\s+", "", excerpt["passage"]) not in re.sub(r"\s+", "", source):
                    raise ValueError("new excerpt is not in preserved source: " + doc["id"])
                item = {"id": doc["id"]+"-"+str(index), "document_id": doc["id"], "title": doc["title"], "url": doc["url"],
                    "source_org": doc["source_org"], "target_population": excerpt["target_population"], "passage": excerpt["passage"],
                    "published_at": doc.get("published_at"), "retrieved_at": meta["retrieved_at"], "kind": "local", "full_text": False,
                    "source_version": meta["sha256"], "topics": excerpt["topics"], "age_range": excerpt.get("age_range", ""),
                    "exclusions": excerpt.get("exclusions", ""), "status": "verified", "license_note": "公开指南必要引用，全文权利归中国营养学会"}
                knowledge.append(item)
                evidence.append({"dataset": "knowledge", "record_id": item["id"], "document_id": doc["id"], "source_url": doc["url"],
                                 "snapshot": meta["path"], "sha256": meta["sha256"], "literal_excerpt_match": True})
    guide_url = "http://dg.cnsoc.org/article/04/hjgfxca3Ra69sKbvqDETbg.html"
    guide_meta, guide_html = cached("knowledge", guide_url)
    if guide_html:
        guides = [
            ("cnsoc-pregnancy-2022", "中国备孕和孕期妇女膳食指南（2022）核心信息", "备孕及孕期妇女", "20220804173627512.jpg", "备孕和孕期妇女：孕吐严重时可少量多餐，保证摄入含必需量碳水化合物的食物；孕中晚期适量增加奶、鱼、禽、蛋、瘦肉；常吃含铁丰富食物并选用碘盐，合理补充叶酸和维生素D；经常户外活动，禁烟酒；愉快孕育新生命，积极准备母乳喂养。", ["孕期", "孕吐", "叶酸", "铁", "碘", "维生素D"]),
            ("cnsoc-lactation-2022", "中国哺乳期妇女膳食指南（2022）核心信息", "哺乳期妇女", "20220804173855200.jpg", "哺乳期妇女：产褥期食物多样不过量，坚持整个哺乳期营养均衡；适量增加优质蛋白质及维生素A的动物性食物和海产品，选用碘盐并合理补充维生素D；家庭支持、愉悦心情、充足睡眠、坚持母乳喂养；增加身体活动促进产后恢复健康体重；多喝汤和水，限制浓茶和咖啡，忌烟酒。", ["哺乳期", "乳母", "蛋白质", "碘", "维生素D", "母乳喂养"]),
        ]
        for doc_id, title, population, image, passage, topics in guides:
            doc = {"id": doc_id, "title": title, "url": guide_url, "source_org": "中国营养学会", "published_at": "2022-08-03",
                   "source_version": guide_meta.get("sha256"), "license_note": "仅用于课程审查的必要图示摘要；图文权利归中国营养学会，商业发布前需核对授权"}
            documents[doc_id] = doc
            item = {"id": doc_id+"-0", "document_id": doc_id, "title": title, "url": guide_url, "source_org": "中国营养学会",
                    "target_population": population, "passage": passage, "published_at": "2022-08-03", "retrieved_at": guide_meta.get("retrieved_at"),
                    "kind": "local", "full_text": False, "source_version": guide_meta.get("sha256"), "topics": topics, "age_range": "成人生命阶段",
                    "exclusions": "图示人工摘要；个体疾病和补充剂剂量需专业评估", "section": "指南图示", "status": "estimated",
                    "content_kind": "image_review_summary", "evidence_image": "data/evidence/knowledge/"+image,
                    "license_note": doc["license_note"]}
            knowledge.append(item)
            evidence.append({"dataset": "knowledge", "record_id": item["id"], "document_id": doc_id, "source_url": guide_url,
                             "snapshot": guide_meta.get("path"), "sha256": guide_meta.get("sha256"), "evidence_image": item["evidence_image"],
                             "review_note": "网页仅列出图示；摘要经图片逐图核对，保留人工摘要状态"})
    extension_path = ROOT / 'data/expansion/reference.json'
    if extension_path.exists():
        from food_agent.catalog_expansion import merge_expansion
        merge_expansion(ingredients, recipes, prices, evidence, load(extension_path))
        price_ids = {p['ingredient_id'] for p in prices if p.get('cost_ready')}
        for recipe in recipes:
            clear = all(not i.get('identity_resolution') and not i.get('unit_resolution') for i in recipe['ingredients'])
            recipe['nutrition_ready'] = clear and all(ingredients[i['ingredient_id']]['nutrition_ready'] for i in recipe['ingredients'])
            recipe['cost_ready'] = clear and all(i['ingredient_id'] in price_ids for i in recipe['ingredients'])
    alias_rows = []
    for r in ingredients.values():
        for alias in {r["name"], *r["aliases"]}:
            alias_rows.append({"alias": alias, "ingredient_id": r["id"]})
    for alias, key in LEGACY.items():
        alias_rows.append({"alias": alias, "ingredient_id": key})
    for alias, key in MAPPING.items():
        alias_rows.append({"alias": alias, "ingredient_id": key})
    bundle = {"ingredients": sorted(ingredients.values(), key=lambda r: r["id"]),
              "recipes": sorted(recipes, key=lambda r: r["id"]), "prices": sorted(prices, key=lambda r: r["ingredient_id"]),
              "documents": sorted(documents.values(), key=lambda r: r["id"]), "knowledge": sorted(knowledge, key=lambda r: r["id"]),
              "aliases": sorted(alias_rows, key=lambda r: (r["alias"], r["ingredient_id"])),
              "price_history": candidates, "evidence": evidence,
              "manifest": {"version": VERSION, "inputs": load(RAW / "manifest.json")["inputs"],
                           "policy": "有依据估算；未知保留；无演示数值回退；本地验收，未发布"}}
    if extension_path.exists():
        bundle['manifest']['reference_expansion'] = {'path': 'data/expansion/reference.json',
            'sha256': hashlib.sha256(extension_path.read_bytes()).hexdigest()}
    validate_bundle(bundle)
    refs = {i["ingredient_id"] for r in recipes for i in r["ingredients"]}
    counts = {"ingredients": len(ingredients), "nutrition_ready": sum(r["nutrition_ready"] for r in ingredients.values()),
        "identity_reviewed_ingredients": sum(r["identity_reviewed"] for r in ingredients.values()),
        "runtime_recipe_candidates": sum(r["planning_ready"] and all(ingredients[i["ingredient_id"]]["identity_reviewed"] for i in r["ingredients"]) for r in recipes),
        "ingredient_status": dict(Counter(r["status"] for r in ingredients.values())), "recipes": len(recipes),
        "recipe_nutrition_ready": sum(r["nutrition_ready"] for r in recipes), "recipe_cost_ready": sum(r["cost_ready"] for r in recipes),
        "recipe_planning_ready": sum(r["planning_ready"] for r in recipes),
        "recipe_strict_ready": sum(r["status"] != "pending" and r["nutrition_ready"] and r["cost_ready"] and r["source_review"] == "page_available" for r in recipes),
        "prices": len(prices), "cost_ready_prices": len(price_ids), "documents": len(documents), "knowledge_excerpts": len(knowledge),
        "recipe_ingredient_ids": len(refs), "missing_recipe_price_ids": sorted(refs-price_ids),
        "missing_recipe_nutrition_ids": sorted(key for key in refs if not ingredients[key]["nutrition_ready"]),
        "nutrient_missing": {k: sum(r.get(k) is None or r['status']=='pending' for r in ingredients.values()) for k in NUTRIENTS},
        "corrections": len(corrections)}
    bundle["manifest"]["counts"] = counts
    dump(OUT / "bundle.json", bundle)
    csv_out(OUT / "ingredients.csv", bundle["ingredients"])
    csv_out(OUT / "prices.csv", bundle["prices"])
    dump(OUT / "recipes.json", bundle["recipes"])
    dump(OUT / "knowledge.json", bundle["knowledge"])
    csv_out(OUT / "id-mapping.csv", [{"dataset": "recipes/ingredients/prices", "old_id": a, "new_id": b, "reason": "原表中文香菜/芫荽且对应做法撒香菜；修正误用的英文ID，不能按英文串改成葱" if a == "spring-onion" else "逐项身份审查，同物异名或原ID误标"} for a, b in MAPPING.items()])
    csv_out(OUT / "history/price-candidates.csv", candidates)
    dump(ROOT / "data/reports/coverage.json", counts)
    dump(ROOT / "data/reports/corrections.json", corrections)
    for dataset, filename in (("ingredients", "ingredient-evidence"), ("recipes", "recipe-evidence"), ("knowledge", "knowledge-evidence")):
        path = OUT / "metadata" / (filename + ".jsonl")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in evidence if e["dataset"] == dataset), encoding="utf-8")
    (OUT / "metadata/price-evidence.jsonl").write_text("".join(json.dumps(p, ensure_ascii=False) + "\n" for p in prices), encoding="utf-8")
    dump(ROOT / "data/manifest.json", bundle["manifest"])
    print(json.dumps(counts, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    integrate()
