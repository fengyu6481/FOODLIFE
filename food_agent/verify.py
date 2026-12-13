from __future__ import annotations

from typing import List, Sequence
from .models import Evidence, PlannedMeal, ShoppingItem, UserProfile, VerificationReport
from .constraints import recipe_violations
from .menu_generation import menu_feedback


def verify_plan(profile: UserProfile, meals: Sequence[PlannedMeal], shopping: Sequence[ShoppingItem], evidence: Sequence[Evidence]) -> VerificationReport:
    violations = [
        f"第{m.day}天{m.meal_type}：{m.recipe.name}触发忌口/过敏约束（{', '.join(recipe_violations(profile.allergies, m.recipe))}）"
        for m in meals if recipe_violations(profile.allergies, m.recipe)
    ]
    total_cost = sum(x.estimated_cost for x in shopping)
    calories = sum(m.recipe.calories * m.servings for m in meals) / max(1, profile.people)
    protein = sum(m.recipe.protein_g * m.servings for m in meals) / max(1, profile.people)
    warnings = []
    if abs(calories - profile.calorie_target * profile.days) > profile.calorie_target * profile.days * 0.25:
        warnings.append(f"总热量约 {calories:.0f} kcal，与目标偏差超过25%")
    if protein < profile.protein_target * profile.days * 0.7:
        warnings.append(f"蛋白质约 {protein:.1f} g，可能低于目标")
    uncertainty = ["图片识别结果置信度较低，请在使用前确认"] if any(getattr(m, "confidence", 1) < 0.6 for m in meals) else []
    # A retrieval overlap score does not establish claim support. Legacy
    # callers now see null until a claim-level evaluation is available.
    support = None
    feedback = menu_feedback(profile, meals, shopping)
    warnings = [message for message in feedback if "热量" in message or "蛋白质" in message]
    uncertainty.extend(message for message in feedback if "准备时间" in message or "重复" in message)
    passed = not violations and total_cost <= profile.budget and not uncertainty
    messages_note = "价格、营养及准备时间均为本地演示估算，后续接入数据库；不代表实测数据。"
    messages = [f"预计采购成本：¥{total_cost:.2f}", f"每日人均热量（按计划天数折算）：{calories / max(1, profile.days):.0f} kcal"]
    messages.append(messages_note)
    return VerificationReport(passed, violations, total_cost > profile.budget, warnings, uncertainty, support, messages)
