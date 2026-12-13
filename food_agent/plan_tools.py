"""Pure calculation and audit tools shared by planner and read-only assistant."""
from __future__ import annotations

from collections import defaultdict
from copy import deepcopy
import math
import re

from .constraints import recipe_violations
from .domain import Audit, Dish, Meal, Member, PlanningContext, Portion
from .ingredients import Ingredient, LocalIngredientRepository, select_ingredients
from .models import Recipe, UserProfile


def legacy_profile(context: PlanningContext) -> UserProfile:
    s = context.settings
    return UserProfile(s.people, s.days, s.preferences, list(set(s.allergies + [a for m in context.members for a in m.allergies])), s.budget,
                       s.calorie_target or 2000, s.protein_target or 60, s.max_prep_minutes)


def allowed_pool(context, repository):
    # Use all safe records, not just a narrow top-N: images and local replacement
    # must be able to select any food for which we have a price and nutrition.
    profile = legacy_profile(context)
    profile_data = profile.__dict__.copy()
    selected = {}
    for item in repository.all():
        if not item.planning_ready:
            continue
        proxy = Recipe(item.name or item.id, "", "", {item.id: 1}, 0, 0, 0, 0, list(item.allergens) + list(item.aliases))
        if recipe_violations(profile.allergies, proxy):
            continue
        if "纯素" in profile.preferences or "全素" in profile.preferences:
            if item.category in {"肉类", "水产", "蛋奶"} or set(item.allergens) & {"鸡蛋", "乳制品"}:
                continue
            if item.id in {"鸡胸肉", "鸡腿肉", "牛肉", "鸡蛋", "虾仁", "虾皮", "鲈鱼", "三文鱼", "金枪鱼", "牛奶", "酸奶"}:
                continue
        elif "素食" in profile.preferences and (item.category in {"肉类", "水产"} or item.id in {"鸡胸肉", "鸡腿肉", "牛肉", "虾仁", "虾皮", "鲈鱼", "三文鱼", "金枪鱼"}):
            continue
        if any(r.rule == "exclude" and r.status == "confirmed" and r.value and recipe_violations([r.value], proxy) for r in context.requirements):
            continue
        selected[item.id] = item
    return selected


def audit_plan(context: PlanningContext, meals: list[Meal], repository, evidence=()) -> Audit:
    result = Audit()
    catalog = {i.id: i for i in repository.all()}
    safe = allowed_pool(context, repository)
    members = {m.id: m for m in context.members}
    expected = {(d, t) for d in range(1, context.settings.days+1) for t in ("早餐", "午餐", "晚餐")}
    if len(meals) != len(expected) or {(m.day, m.meal_type) for m in meals} != expected:
        result.hard_errors.append("每天必须恰好有早餐、午餐、晚餐，不能缺餐或重复餐次。")
    if len(members) != context.settings.people:
        result.hard_errors.append("成员数与用餐人数不一致。")
    ids = [m.id for m in meals] + [d.id for m in meals for d in m.dishes]
    if len(ids) != len(set(ids)):
        result.hard_errors.append("餐次和菜品 ID 必须唯一。")
    totals = defaultdict(float)
    unknown_cost = set()
    daily = {m.id: {str(d): [0., 0., 0., 0.] for d in range(1, context.settings.days+1)} for m in context.members}
    valid_evidence = {e.id for e in evidence}
    for meal in meals:
        per_meal = {mid: [0., 0., 0., 0.] for mid in members}
        if max((d.prep_minutes for d in meal.dishes), default=0) > context.settings.max_prep_minutes:
            result.hard_errors.append(f"第{meal.day}天{meal.meal_type}预计准备时间超过限制（时间仍为估算）。")
        for dish in meal.dishes:
            portion_ids = [p.member_id for p in dish.portions]
            if set(portion_ids) != set(members) or len(portion_ids) != len(members):
                result.hard_errors.append(f"{dish.name}须为每个成员恰好提供一份用量记录。")
            instructions = dish.name + " " + " ".join(dish.steps) + " " + " ".join(p.preparation for p in dish.portions)
            listed = {name for p in dish.portions for name in p.ingredients}
            listed_labels = {key for key in listed}
            for key in listed:
                if key in catalog:
                    listed_labels.update([catalog[key].name or key, *catalog[key].aliases])
            for key, item in catalog.items():
                label = item.name or key
                # A named cooked staple can be made from measured raw grains.
                # This is a recipe-name exception, never an ID/nutrient alias.
                cooked_from = {'millet-congee': 'millet', 'rice-cooked': 'rice-dry',
                               '小米粥': '小米', '米饭': '大米'}
                if key in cooked_from and cooked_from[key] in listed:
                    continue
                if label in instructions and key not in listed and label not in listed_labels:
                    result.hard_errors.append(f"{dish.name}的菜名/做法包含未计量食材：{label}。如需使用须在份量表计量规范ID {key}；否则改写步骤，只保留实际所用食材，不得将相近变体混用。")
            for name in ("酱油", "蚝油", "花生", "黄油", "奶酪", "芝麻", "蜂蜜", "白糖", "料酒", "辣椒", "大蒜", "蒜香", "蒜末", "葱花", "姜片", "香油", "醋"):
                stem = {"蒜香": "蒜", "蒜末": "蒜", "葱花": "葱", "姜片": "姜"}.get(name, name)
                if name in instructions and not any(stem in label for label in listed_labels):
                    result.hard_errors.append(f"{dish.name}含未核价或未计量配料：{name}。")
            dish_totals = {}
            for portion in dish.portions:
                if portion.member_id not in members:
                    result.hard_errors.append(f"{dish.name}引用不存在的成员。")
                    continue
                if not portion.ingredients:
                    result.hard_errors.append(f"{dish.name}存在空食材用量。")
                nutrients = [0., 0., 0., 0.]
                nutrient_missing = [False, False, False, False]
                for name, amount in portion.ingredients.items():
                    if not math.isfinite(amount) or not 0 < amount <= 1000:
                        result.hard_errors.append(f"{dish.name}：{name}每人用量必须为0–1000 g/ml内的正数。")
                        continue
                    if name not in safe:
                        result.hard_errors.append(f"{dish.name}：食材{name}未批准、触发忌口或缺少核算数据。")
                        if name not in catalog:
                            nutrient_missing = [True] * 4
                            unknown_cost.add(name)
                            continue
                        record = catalog[name]
                        proxy = Recipe(record.name or name, "", "", {name: 1}, 0, 0, 0, 0,
                                       list(record.allergens) + list(record.aliases))
                        allergies = legacy_profile(context).allergies
                        if recipe_violations(allergies, proxy):
                            continue
                        preferences = legacy_profile(context).preferences
                        vegan = any(x in ("纯素", "全素") for x in preferences)
                        vegetarian = vegan or "素食" in preferences
                        if vegetarian and (record.category in ("肉类", "水产") or vegan and
                                (record.category == "蛋奶" or set(record.allergens) & {"鸡蛋", "乳制品"})):
                            continue
                        if any(rule.rule == "exclude" and rule.status == "confirmed" and rule.value and
                               recipe_violations([rule.value], proxy) for rule in context.requirements):
                            continue
                        if catalog[name].price is None:
                            unknown_cost.add(catalog[name].name or name)
                    record = catalog[name]
                    totals[name] += amount
                    if record.sodium_mg is None:
                        note = f"{record.name or name}缺少钠数据，不能判定盐/钠摄入完整或低盐目标达成。"
                        if note not in result.data:
                            result.data.append(note)
                    for k in range(4):
                        if record.nutrition[k] is None:
                            nutrient_missing[k] = True
                            result.nutrition.append(f"{record.name or name}缺少核心营养字段，不能判定完整摄入或目标达标。")
                        else:
                            nutrients[k] += record.nutrition[k] * amount / 100
                dish_totals[portion.member_id] = [None if nutrient_missing[k] else round(v, 3) for k, v in enumerate(nutrients)]
                for k in range(4):
                    if nutrient_missing[k]:
                        per_meal[portion.member_id][k] = None
                    elif per_meal[portion.member_id][k] is not None:
                        per_meal[portion.member_id][k] += nutrients[k]
            result.dish_nutrition[dish.id] = dish_totals
            if not dish.evidence_ids:
                result.evidence.append(f"{dish.name}没有关联检索证据；食材数字另见数据来源。")
            elif set(dish.evidence_ids) - valid_evidence:
                result.hard_errors.append(f"{dish.name}引用了不存在的证据 ID。")
            for rule in context.requirements:
                if rule.status != "confirmed" or not rule.start_day <= meal.day <= rule.end_day:
                    continue
                if rule.rule == "warm" and dish.serving_temperature != "warm":
                    result.hard_errors.append(f"{dish.name}未按已确认要求安排为温热食用。")
                cold_pattern = r"(?:凉拌|冷藏后食用|冰镇)"
                positive_instructions = re.sub(r"(?:避免|禁止|不得|不能|不要|不做|不宜|不建议|不|勿|别)(?:再|进行)?"+cold_pattern+r"(?:[、和或及]"+cold_pattern+r")*", "", instructions)
                if rule.rule == "warm" and any(w in positive_instructions for w in ("凉拌", "冷藏后食用", "冰镇")):
                    result.hard_errors.append(f"{dish.name}做法与温热食用要求矛盾。")
        result.meal_nutrition[meal.id] = {k: [round(v, 3) if v is not None else None for v in vs] for k, vs in per_meal.items()}
        for mid, nutrients in per_meal.items():
            if str(meal.day) in daily[mid]:
                for k in range(4):
                    current = daily[mid][str(meal.day)][k]
                    daily[mid][str(meal.day)][k] = None if current is None or nutrients[k] is None else current + nutrients[k]
    for name, grams in sorted(totals.items()):
        item = catalog[name]
        cost = item.cost(grams) if item.price is not None else None
        result.shopping.append({"食材": item.name or name, "ingredient_id": name, "数量": round(grams/1000, 4), "单位": item.unit,
                                "类别": item.group, "单价": item.price, "费用": round(cost, 2) if cost is not None else None, "来源": item.source})
    missing_cost = sorted(unknown_cost | {row["食材"] for row in result.shopping if row["费用"] is None})
    result.total_cost = None if missing_cost else round(sum(row["费用"] for row in result.shopping), 2)
    if missing_cost:
        result.data.append("以下食材缺少可核验价格，成本不完整，不能判定预算通过：" + "、".join(missing_cost))
    if not missing_cost and result.total_cost > context.settings.budget:
        result.hard_errors.append(f"总费用 {result.total_cost:.2f} 元超过预算 {context.settings.budget:.2f} 元。")
    for member in context.members:
        # Global targets are adult defaults only if explicitly supplied; never
        # turn a child's missing individual target into the adult default.
        child = member.age is not None and member.age < 18 or any("小孩" in b or "儿童" in b for b in member.background)
        kcal_target = member.calorie_target or (None if child else context.settings.calorie_target)
        protein_target = member.protein_target or (None if child else context.settings.protein_target)
        for day, values in daily[member.id].items():
            if kcal_target and values[0] is not None and not .75*kcal_target <= values[0] <= 1.25*kcal_target:
                result.nutrition.append(f"{member.name}第{day}天热量 {values[0]:.0f} kcal 偏离明确目标超过25%。")
            if kcal_target and values[0] is None or protein_target and values[1] is None:
                result.nutrition.append(f"{member.name}第{day}天存在营养缺失，不能判定目标达成。")
            if protein_target and values[1] is not None and values[1] < .7*protein_target:
                result.nutrition.append(f"{member.name}第{day}天蛋白质 {values[1]:.1f} g 低于明确目标70%。")
        if not kcal_target:
            result.nutrition.append(f"{member.name}未提供个人热量目标，仅报告估算摄入，不判定达标。")
    result.member_daily = {mid: {day: [round(v, 3) if v is not None else None for v in ns] for day, ns in days.items()} for mid, days in daily.items()}
    for r in context.requirements:
        if r.status != "confirmed":
            result.hard_errors.append(f"要求尚待澄清：{r.original}")
        elif r.rule in ("other", "background") or r.check != "programmatic":
            result.special.append(f"{r.original}：已进入生成上下文，仍需语义/专业核验，不代表医学安全通过。")
    if context.pending_questions:
        result.hard_errors.append("仍有关键问题待确认。")
    from .food_database import demo_mode, FoodCatalog
    if demo_mode():
        result.data.append("营养按生的可食部分计算，价格为演示估算；不含包装起购量、损耗、运费。")
    else:
        result.data.append("数据版本：" + FoodCatalog().manifest()["version"] + "；营养按各食材明确的状态及可食部基准计算；成本含已注明的典型可食率估算，不含包装起购量和运费。")
        result.data.append("按已知数值及明确标注的估值核算；任何缺失营养不视为0，缺价时成本不完整。批发后备价、旧价及估算依据见各食材来源。")
    result.data.append("准备时间和食用温度为计划值，不能证明实际烹饪安全。")
    result.hard_errors = list(dict.fromkeys(result.hard_errors))
    return result


def split_legacy(context: PlanningContext, legacy, repository) -> list[Meal]:
    """Explicit adapter for existing CLI/offline fixtures. No inferred child dose."""
    records = {i.id: i for i in repository.all()}
    meals = []
    for entry in legacy.meals:
        buckets = {"主食": {}, "主菜": {}, "配菜": {}}
        for name, amount in entry.recipe.ingredients.items():
            group = records[name].group
            role = "主食" if group == "主食" else "主菜" if group in ("蛋白质", "蛋奶") else "配菜"
            buckets[role][name] = amount
        dishes = []
        for role, amounts in buckets.items():
            if not amounts:
                continue
            name = "温煮" + "、".join(records[n].name or n for n in amounts if n not in ("盐", "橄榄油", "salt", "oil-olive"))
            dishes.append(Dish(name=name, role=role, prep_minutes=entry.recipe.prep_minutes,
                               serving_temperature="warm", steps=[f"将{'、'.join(records[n].name or n for n in amounts)}清洗处理，充分加热熟透后温热食用。"],
                               portions=[Portion(member_id=m.id, ingredients=deepcopy(amounts)) for m in context.members]))
        meals.append(Meal(day=entry.day, meal_type=entry.meal_type, dishes=dishes))
    return meals
