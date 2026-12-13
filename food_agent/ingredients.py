"""Formal food repository; demonstration data requires explicit demo mode."""
from dataclasses import dataclass
from typing import Protocol

from .constraints import recipe_violations
from .data import PRODUCT_CATALOG
from .models import Recipe, UserProfile


@dataclass(frozen=True)
class Ingredient:
    id: str
    group: str
    price: float | None
    unit: str
    nutrition: tuple[float | None, float | None, float | None, float | None]
    allergens: tuple[str, ...] = ()
    source: str = "项目本地演示估算，非数据库实测"
    name: str = ""
    status: str = "demo"
    planning_ready: bool = True
    category: str = ""
    aliases: tuple[str, ...] = ()
    sodium_mg: float | None = None
    data_version: str = "demo-v1"
    nutrition_ready: bool = True

    @property
    def amount_unit(self):
        return "ml" if self.unit == "L" else "g"

    def cost(self, amount):
        if self.price is None:
            raise ValueError("食材缺少可换算价格：" + (self.name or self.id))
        return amount / 1000 * self.price

    def as_dict(self):
        return {"id": self.id, "名称": self.name or self.id, "类别": self.group, "单价": self.price,
                "计价单位": self.unit, "用量单位": self.amount_unit,
                "每100单位营养": dict(zip(("kcal", "protein", "carbs", "fat"), self.nutrition)),
                "过敏原": list(self.allergens), "来源": self.source,
                "状态": self.status, "可用于规划": self.planning_ready, "数据版本": self.data_version}


# kcal, protein, carbohydrate, fat. Explicit records, never model-generated.
_ROWS = {
    "大米": ("主食", (346, 7.4, 77.2, .8), ()),
    "燕麦": ("主食", (389, 16.9, 66.3, 6.9), ("麸质",)),
    "小米": ("主食", (361, 9, 75.1, 3.1), ()),
    "藜麦": ("主食", (368, 14.1, 64.2, 6.1), ()),
    "意大利面": ("主食", (350, 12, 72, 1.5), ("麸质",)),
    "面条": ("主食", (350, 10, 75, 1.5), ("麸质",)),
    "全麦面包": ("主食", (247, 12, 41, 4), ("麸质",)),
    "全麦饼": ("主食", (300, 8, 50, 8), ("麸质",)),
    "土豆": ("主食", (77, 2, 17, .1), ()),
    "红薯": ("主食", (86, 1.6, 20, .1), ()),
    "玉米": ("主食", (96, 3.4, 21, 1.5), ()),
    "鸡胸肉": ("蛋白质", (120, 23, 0, 2.6), ()),
    "鸡腿肉": ("蛋白质", (145, 19, 0, 7), ()),
    "牛肉": ("蛋白质", (150, 20, 0, 7), ()),
    "鸡蛋": ("蛋白质", (144, 13, 1, 10), ("鸡蛋",)),
    "豆腐": ("蛋白质", (85, 8, 2, 5), ("大豆",)),
    "黄豆": ("蛋白质", (446, 36, 30, 20), ("大豆",)),
    "虾仁": ("蛋白质", (85, 20, 0, .5), ("甲壳类",)),
    "虾皮": ("补充", (153, 30, 2, 2), ("甲壳类",)),
    "鲈鱼": ("蛋白质", (105, 19, 0, 3), ("鱼类",)),
    "三文鱼": ("蛋白质", (208, 20, 0, 13), ("鱼类",)),
    "金枪鱼": ("蛋白质", (109, 24, 0, 1), ("鱼类",)),
    "牛奶": ("蛋奶", (61, 3.2, 4.8, 3.3), ("乳制品",)),
    "酸奶": ("蛋奶", (72, 3.5, 9, 2.5), ("乳制品",)),
    "西兰花": ("蔬菜", (34, 2.8, 7, .4), ()),
    "番茄": ("蔬菜", (18, .9, 3.9, .2), ()),
    "洋葱": ("蔬菜", (40, 1.1, 9.3, .1), ()),
    "胡萝卜": ("蔬菜", (41, .9, 10, .2), ()),
    "生菜": ("蔬菜", (15, 1.4, 2.9, .2), ()),
    "黄瓜": ("蔬菜", (15, .7, 3.6, .1), ()),
    "青豆": ("蔬菜", (81, 5.4, 14, .4), ()),
    "菠菜": ("蔬菜", (23, 2.9, 3.6, .4), ()),
    "青菜": ("蔬菜", (15, 1.5, 2.2, .2), ()),
    "香菇": ("蔬菜", (34, 2.2, 7, .5), ()),
    "蘑菇": ("蔬菜", (22, 3.1, 3.3, .3), ()),
    "香蕉": ("水果", (89, 1.1, 23, .3), ()),
    "苹果": ("水果", (52, .3, 14, .2), ()),
    "牛油果": ("水果", (160, 2, 9, 15), ()),
    "坚果": ("补充", (600, 20, 20, 54), ("坚果", "花生")),
    "紫菜": ("补充", (250, 26, 30, 3), ()),
    "橄榄油": ("调料", (810, 0, 0, 90), ()),
    "盐": ("调料", (0, 0, 0, 0), ()),
}


class IngredientRepository(Protocol):
    def all(self) -> list[Ingredient]: ...


class LocalIngredientRepository:
    def all(self):
        from .food_database import FoodCatalog, demo_mode
        if not demo_mode():
            catalog = FoodCatalog()
            prices = {r["ingredient_id"]: r for r in catalog.records("prices")}
            version = catalog.manifest()["version"]
            result = []
            for r in catalog.records("ingredients"):
                p = prices.get(r["id"], {})
                price = p.get("normalized_price") if p.get("cost_ready") else None
                group = r["group"]
                nutrition_ready = bool(r.get("nutrition_ready"))
                # Planning availability is broader than cost completeness: a food with
                # a known identity and at least core nutrition can be proposed, while
                # missing prices remain visible as an incomplete budget.
                can_plan = r.get("identity_reviewed", r.get("status") != "pending")
                result.append(Ingredient(r["id"], group, price, "L" if r["unit"] == "ml" else "kg",
                    tuple(r.get(k) if r["status"] != "pending" else None for k in ("kcal", "protein_g", "carbs_g", "fat_g")),
                    tuple(r.get("allergens", [])),
                    r.get("source_url", "") + ('；参考估算：'+r['estimation_method'] if r.get('estimation_method') else '') + ("；价格：" + p.get("source_url", "") + ('；'+p['estimation_method'] if p.get('estimation_method') else '') if p else "；缺价"),
                    r["name"], r["status"], can_plan,
                    r["category"], tuple(r.get("aliases", [])), r.get("sodium_mg") if r["status"] != "pending" else None, version, nutrition_ready))
            return result
        records = []
        for name, (group, nutrients, allergens) in _ROWS.items():
            _, unit, price = PRODUCT_CATALOG.get(name, ("调料", "kg", 3))
            records.append(Ingredient(name, group, price, unit, nutrients, allergens))
        return records

    def resolve(self, value):
        from .food_database import FoodCatalog, demo_mode
        if demo_mode():
            if value not in _ROWS:
                raise ValueError("食材未收录：" + value)
            return value
        return FoodCatalog().resolve(value)


def select_ingredients(profile: UserProfile, repository: IngredientRepository | None = None):
    records = (repository or LocalIngredientRepository()).all()
    vegetarian = any(p in ("素食", "纯素", "全素") for p in profile.preferences)
    vegan = any(p in ("纯素", "全素") for p in profile.preferences)
    allowed = []
    for item in records:
        # The legacy offline calculator needs complete inputs. Model planning
        # uses allowed_pool and can supplement incomplete reviewed identities.
        if not item.planning_ready or not item.nutrition_ready or item.price is None:
            continue
        proxy = Recipe(item.name or item.id, "", "", {item.id: 1}, 0, 0, 0, 0, list(item.allergens) + list(item.aliases))
        if recipe_violations(profile.allergies, proxy):
            continue
        if vegetarian and (item.category in ("肉类", "水产") or PRODUCT_CATALOG.get(item.id, ("",))[0] in ("肉禽", "水产")):
            continue
        if vegan and (item.group == "蛋奶" or "鸡蛋" in item.allergens or "乳制品" in item.allergens or item.id == "鸡蛋"):
            continue
        if item.id in ("黄豆", "soybean-dry") and profile.max_prep_minutes < 90:
            continue
        allowed.append(item)
    groups = {g: [i for i in allowed if i.group == g] for g in ("主食", "蛋白质", "蔬菜", "水果", "蛋奶", "调料")}
    # Lower total-period budgets favor economical foods; preferences promote
    # ingredients, while cuisine and cooking preferences are handled at dish stage.
    daily_budget = profile.budget / profile.people / profile.days
    def rank(item):
        liked = any((item.id in p or (item.name and item.name in p) or "鸡肉" in p and item.id in ("鸡胸肉", "鸡腿肉", "chicken-breast", "chicken-thigh"))
                    and not p.startswith(("不", "少")) for p in profile.preferences)
        if item.group == "主食":
            if "西式" in profile.preferences:
                return (not liked, item.id not in ("意大利面", "全麦面包", "土豆", "燕麦"), item.price if item.price is not None else 1e9)
            return (not liked, item.nutrition[0] < 240, item.price if item.price is not None else 1e9)
        protein = item.nutrition[1]
        cost = item.cost(100) if item.price is not None else 1e9
        if "高蛋白" in profile.preferences and item.group == "蛋白质":
            return (not liked, cost / max(protein, 1) if item.price is not None else 1e9)
        return (not liked, item.price if daily_budget < 30 and item.price is not None else -protein if item.group == "蛋白质" else (item.price if item.price is not None else 1e9))
    pool = []
    for group, count in (("主食", 4), ("蛋白质", 4), ("蔬菜", 6), ("水果", 2), ("蛋奶", 1), ("调料", 2)):
        pool.extend(sorted(groups[group], key=rank)[:count])
    return {i.id: i for i in pool}


def compute_recipe(name, meal_type, cuisine, amounts, pool, minutes, steps, source):
    totals = [None if any(pool[i].nutrition[k] is None for i in amounts) else sum(pool[i].nutrition[k] * amount / 100 for i, amount in amounts.items()) for k in range(4)]
    allergens = sorted({a for i in amounts for a in pool[i].allergens})
    return Recipe(name, meal_type, cuisine, amounts, *[round(v, 1) if v is not None else None for v in totals],
                  allergens, [], minutes, steps, source)
