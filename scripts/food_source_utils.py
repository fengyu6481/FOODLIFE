"""Small HTML extraction helpers for preserved food evidence (stdlib only)."""
import hashlib
import html
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]


def plain(value):
    value = re.sub(r"<(script|style)\b[^>]*>.*?</\1>", " ", value, flags=re.S | re.I)
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]*>", " ", value))).strip()


def rows(text):
    return [[plain(c) for c in re.findall(r"<t[dh]\b[^>]*>(.*?)</t[dh]>", tr, re.S | re.I)]
            for tr in re.findall(r"<tr\b[^>]*>(.*?)</tr>", text, re.S | re.I)]


def cached(group, url):
    key = hashlib.sha256(url.encode()).hexdigest()
    path = ROOT / "data/evidence" / group / (key + ".json")
    if not path.exists():
        return {}, ""
    meta = json.loads(path.read_text(encoding="utf-8"))
    if "sha256" not in meta:
        return meta, ""
    raw = (ROOT / meta["path"]).read_bytes()
    if hashlib.sha256(raw).hexdigest() != meta["sha256"]:
        raise ValueError("evidence checksum mismatch: " + url)
    charset = meta.get("charset", "utf-8")
    if charset.lower() in ("gb2312", "gbk", "gb18030"):
        charset = "gb18030"
    return meta, raw.decode(charset, errors="replace")


def nutrition_page(text):
    title_match = re.search(r"<title[^>]*>(.*?)</title>", text, re.S | re.I)
    title = plain(title_match.group(1)).removesuffix("-食物营养成分查询平台") if title_match else ""
    values = {}
    labels = {"Energy": "kcal", "Protein": "protein_g", "CHO": "carbs_g", "Fat": "fat_g",
              "Dietary fiber": "fiber_g", "Cholesterol": "cholesterol_mg", "Ca": "calcium_mg",
              "Fe": "iron_mg", "Na": "sodium_mg", "Edible": "edible_percent", "SFA": "sfa_percent"}
    for cells in rows(text):
        for i, cell in enumerate(cells[:-1]):
            for label, field in labels.items():
                if "(" + label + ")" in cell or "（" + label + "）" in cell:
                    raw = cells[i+1]
                    match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(kJ|kcal|g|mg|%)?", raw)
                    values[field] = {"raw": raw, "value": float(match.group(1)) if match else None,
                                     "unit": match.group(2) if match else None}
    return title, values
