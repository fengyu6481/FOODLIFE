from __future__ import annotations

from collections import defaultdict
from typing import Dict, List, Sequence
from .ingredients import LocalIngredientRepository, select_ingredients
from .models import PlannedMeal, ShoppingItem, UserProfile


def analyze_constraints(profile: UserProfile) -> Dict[str, object]:
    return {"allergies": set(profile.allergies), "preferences": set(profile.preferences), "budget": profile.budget}


def optimize_menu(profile: UserProfile) -> List[PlannedMeal]:
    from .menu_generation import offline_menu
    return offline_menu(profile, select_ingredients(profile))


def build_shopping_list(meals: Sequence[PlannedMeal]) -> List[ShoppingItem]:
    quantities: Dict[str, float] = defaultdict(float)
    for meal in meals:
        for ingredient, grams in meal.recipe.ingredients.items():
            quantities[ingredient] += grams * meal.servings / 1000
    result = []
    records = {i.id: i for i in LocalIngredientRepository().all()}
    for ingredient, quantity in sorted(quantities.items()):
        if ingredient not in records:
            raise ValueError("采购清单出现未收录食材")
        record = records[ingredient]
        result.append(ShoppingItem(ingredient, round(quantity, 4), record.unit, record.group,
                                   record.price, round(quantity * record.price, 2) if record.price is not None else None))
    return result
