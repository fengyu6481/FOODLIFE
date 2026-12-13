from __future__ import annotations

import re
from typing import Iterable

from .models import Recipe


_PREFIXES = ("不吃", "不要", "忌口", "忌食", "过敏", "不能吃", "不食用", "不接受")
_ALIASES = {
    "海鲜": {"鱼类", "甲壳类", "鱼", "虾", "蟹", "贝类", "鱿鱼"},
    "水产": {"鱼类", "甲壳类", "鱼", "虾", "蟹", "贝类", "鱿鱼"},
    "牛": {"牛肉"},
    "猪": {"猪肉"},
    "鸡": {"鸡肉", "鸡胸肉", "鸡腿肉"},
    "鸡肉": {"鸡肉", "鸡胸肉", "鸡腿肉"},
    "乳制品": {"乳制品", "牛奶", "酸奶"},
    "大豆": {"大豆", "黄豆", "豆腐", "豆浆"},
    "麸质": {"麸质", "面条", "面包", "全麦饼", "意大利面", "燕麦"},
    "鱼类": {"鱼类", "鲈鱼", "三文鱼", "金枪鱼"},
    "甲壳类": {"甲壳类", "虾", "蟹"},
    "坚果": {"坚果", "花生"},
}


def normalize_restriction(value: str) -> str:
    text = re.sub(r"[，。,.、；;：:！!？?\s]+$", "", value.strip())
    changed = True
    while changed:
        changed = False
        for prefix in _PREFIXES:
            if text.startswith(prefix):
                text = text[len(prefix):].strip()
                changed = True
    if text.endswith("过敏"):
        text = text[:-2]
    return text.strip()


def restriction_matches(restriction: str, recipe: Recipe) -> bool:
    query = normalize_restriction(restriction)
    if not query:
        return False
    terms = set(_ALIASES.get(query, {query}))
    searchable = {recipe.name, *recipe.ingredients.keys(), *recipe.allergens}
    return any(term and any(term in item for item in searchable) for term in terms)


def recipe_violations(restrictions: Iterable[str], recipe: Recipe) -> list[str]:
    return [r for r in restrictions if restriction_matches(r, recipe)]
