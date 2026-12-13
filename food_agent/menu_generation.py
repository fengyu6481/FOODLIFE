"""Ingredient-first menu generation and validation, with explicit offline fallback."""
from collections import Counter

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .ingredients import compute_recipe
from .llm import LLMError
from .models import PlannedMeal


class DishSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    day: int = Field(ge=1, le=7)
    meal_type: str
    name: str = Field(min_length=2, max_length=100)
    cuisine: str = "中式"
    ingredients: dict[str, float]
    prep_minutes: int = Field(ge=1, le=480)
    steps: list[str] = Field(min_length=1, max_length=15)


class MenuSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    meals: list[DishSpec] = Field(min_length=3, max_length=21)


def decode_menu(payload, profile, pool, source):
    try:
        spec = MenuSpec.model_validate_json(payload) if isinstance(payload, str) else MenuSpec.model_validate(payload)
    except (ValidationError, ValueError, TypeError) as exc:
        raise LLMError("菜品方案 JSON 格式或字段错误，请使用规定的 meals 结构。") from exc
    expected = {(d, t) for d in range(1, profile.days + 1) for t in ("早餐", "午餐", "晚餐")}
    actual = [(m.day, m.meal_type) for m in spec.meals]
    if set(actual) != expected or len(actual) != len(expected):
        raise LLMError("菜品方案缺餐、重复餐次或天数不符；每天必须包含早餐、午餐、晚餐。")
    meals = []
    for m in spec.meals:
        if not m.ingredients or set(m.ingredients) - set(pool):
            extra = sorted(set(m.ingredients) - set(pool))
            raise LLMError(f"第{m.day}天{m.meal_type}使用未批准或禁用食材 {extra}，必须仅引用候选食材 id，且不可为空。")
        if any(not 0 < amount <= 1000 for amount in m.ingredients.values()):
            raise LLMError("菜品食材用量必须为每人 0–1000 g/ml 范围内的正数。")
        # Additional food names in titles/steps can conceal unlisted allergens.
        from .ingredients import LocalIngredientRepository
        instructions = m.name + " " + " ".join(m.steps)
        listed_labels = {label for key in m.ingredients for label in (key, pool[key].name, *pool[key].aliases) if label}
        for extra in ("酱油", "蚝油", "花生", "辣椒", "料酒", "黄油", "奶酪", "芝麻", "蜂蜜", "白糖"):
            if extra in instructions and not any(extra in label for label in listed_labels):
                raise LLMError(f"第{m.day}天{m.meal_type}步骤包含未批准的调味食材 {extra}，请删除或替换。")
        for ingredient in LocalIngredientRepository().all():
            label = ingredient.name or ingredient.id
            if label in instructions and ingredient.id not in m.ingredients and label not in listed_labels:
                raise LLMError(f"第{m.day}天{m.meal_type}菜名或步骤包含未列入用量的食材 {ingredient.id}，请补全食材并重新审核。")
        recipe = compute_recipe(m.name, m.meal_type, m.cuisine, m.ingredients, pool,
                                m.prep_minutes, m.steps, source)
        meals.append(PlannedMeal(m.day, m.meal_type, recipe, profile.people))
    return sorted(meals, key=lambda m: (m.day, ("早餐", "午餐", "晚餐").index(m.meal_type)))


def offline_menu(profile, pool):
    """Compose dishes from approved foods, rather than selecting fixed recipes."""
    groups = {g: [i for i in pool.values() if i.group == g] for g in ("主食", "蛋白质", "蔬菜", "水果", "蛋奶")}
    if any(not groups[g] for g in ("主食", "蛋白质", "蔬菜")):
        raise LLMError("当前忌口下缺少主食、蛋白质或蔬菜候选，无法生成完整菜单，请调整约束或扩充食材库。")
    # Keep at least one energy-dense staple; potato-only menus underfeed people.
    staples = sorted(groups["主食"], key=lambda i: (i.nutrition[0] < 240, i.price))
    cuisine = next((p for p in profile.preferences if p in ("西式", "日式", "中式")), "中式")
    light = any(p in ("清淡", "少油", "低脂", "不辣") for p in profile.preferences)
    methods = ("清蒸", "炖煮", "汆煮") if light else ("煎炒", "焖煮", "清蒸")
    if cuisine == "西式":
        methods = ("香煎", "炖煮", "拌煮") if not light else ("蒸煮", "炖煮", "拌煮")
    if cuisine == "日式":
        methods = ("蒸煮", "焖煮", "煎煮")
    meals = []
    per_meal_budget = profile.budget / profile.people / profile.days / 3
    for day in range(1, profile.days + 1):
        for slot, meal_type in enumerate(("早餐", "午餐", "晚餐")):
            n = (day - 1) * 3 + slot
            staple = staples[(day - 1 + slot) % len(staples)]
            protein = groups["蛋白质"][(n + day - 1) % len(groups["蛋白质"])]
            veg = groups["蔬菜"][n % len(groups["蔬菜"])]
            veg2 = groups["蔬菜"][(n + day) % len(groups["蔬菜"])]
            amounts = {staple.id: 100 if staple.nutrition[0] >= 240 else 300,
                       protein.id: 100 if meal_type == "早餐" else 160,
                       veg.id: 100, veg2.id: 100}
            # Choose affordable proteins before reducing portions; preserve
            # full portions and report infeasible budgets instead of starvation.
            if sum(pool[i].cost(v) for i, v in amounts.items()) > per_meal_budget:
                cheap = sorted(groups["蛋白质"], key=lambda i: i.price)
                protein = cheap[(day - 1 + slot) % min(2, len(cheap))]
                amounts = {staple.id: amounts[staple.id], protein.id: 160, veg.id: 100, veg2.id: 100}
            for key in ("橄榄油", "oil-olive"):
                if key in pool:
                    amounts[key] = 3 if light else 6
            for key in ("盐", "salt"):
                if key in pool:
                    amounts[key] = 1
            if protein.id in ("黄豆", "soybean-dry"):
                amounts[protein.id] = 40
            # Allocate staple energy from the user's daily target. Do not ask
            # the model or fixed recipe totals to invent nutrition values.
            other_energy = sum(pool[i].nutrition[0] * v / 100 for i, v in amounts.items() if i != staple.id)
            target = max(50, (profile.calorie_target / 3 - other_energy) * 100 / staple.nutrition[0])
            amounts[staple.id] = round(min(200 if staple.nutrition[0] >= 240 else 500, target))
            method = methods[(day - 1 + slot) % len(methods)]
            # Day-dependent ingredient combinations vary meals while reusing
            # purchased ingredients. Method affects steps and oil amounts.
            label = lambda item: item.name or item.id
            name = f"{method}{label(protein)}配{label(veg)}{label(staple)}"
            minutes = 25 if method == "炖煮" else 20
            steps = [f"将{label(staple)}煮熟；清洗并切好{label(veg)}和{label(veg2)}。",
                     f"将{label(protein)}彻底加热熟透，以{method}方式与蔬菜组合。",
                     "使用食材表中列出的油、盐；不额外加入其他调味食材。"]
            if protein.id in ("黄豆", "soybean-dry"):
                minutes = 120
                steps.insert(0, "干黄豆提前充分浸泡，再煮至完全熟透；浸泡等待时间另计。")
            if "快手" in profile.preferences or profile.max_prep_minutes < 20:
                # This is an estimate, never clamp time to falsely pass a limit.
                minutes = max(20, minutes) if protein.id in ("黄豆", "soybean-dry") else 20
            recipe = compute_recipe(name, meal_type, cuisine, amounts, pool, minutes, steps, "离线食材组合")
            meals.append(PlannedMeal(day, meal_type, recipe, profile.people))
    return meals


def menu_feedback(profile, meals, shopping):
    errors = []
    cost = sum(i.estimated_cost for i in shopping)
    if cost > profile.budget:
        errors.append(f"总费用 {cost:.2f} 元超过总预算 {profile.budget:.2f} 元，请替换昂贵食材；不得删除餐次或用极小份量规避预算。")
    if any(m.recipe.prep_minutes > profile.max_prep_minutes for m in meals):
        errors.append("有餐次准备时间超出限制，请改为更快的做法。")
    signatures = Counter((m.meal_type, tuple(sorted(m.recipe.ingredients)), tuple(m.recipe.steps)) for m in meals)
    if profile.days > 1 and any(count > 1 for count in signatures.values()):
        errors.append("跨天出现相同菜品和食材组合，请改变搭配或做法，避免每天重复三餐。")
    for day in range(1, profile.days + 1):
        daily = [m for m in meals if m.day == day]
        kcal = sum(m.recipe.calories for m in daily)
        protein = sum(m.recipe.protein_g for m in daily)
        if not .75 * profile.calorie_target <= kcal <= 1.25 * profile.calorie_target:
            errors.append(f"第{day}天人均热量 {kcal:.0f} kcal 与目标偏差超过25%。")
        if protein < .7 * profile.protein_target:
            errors.append(f"第{day}天人均蛋白质 {protein:.1f} g 低于目标70%。")
    return errors
