from __future__ import annotations

from .llm import LLMError, LLMProvider, configured_provider
from .models import ParsedUserRequest, PlanResult, UserProfile
from .planner import build_shopping_list
from .retrieval import retrieve_evidence
from .verify import verify_plan
from .vision import recognize_dish
from .ingredients import select_ingredients
from .menu_generation import decode_menu, offline_menu, menu_feedback


def plan_meals(profile: UserProfile, image_path: str | None = None,
               provider: LLMProvider | None = None, use_llm: bool = True) -> PlanResult:
    profile = ParsedUserRequest.model_validate(profile.__dict__).to_profile()
    trace = ["constraint-agent: parsed user preferences, allergy and budget constraints"]
    candidates = recognize_dish(image_path)
    if candidates:
        trace.append("vision-agent: produced Top-K dish candidates without uploading the image")
    pool = select_ingredients(profile)
    trace.append(f"ingredient-planner: 根据忌口、偏好和总预算筛选 {len(pool)} 种食材；预算覆盖 {profile.people} 人 {profile.days} 天")
    meals = offline_menu(profile, pool)
    baseline = build_shopping_list(meals)
    initial_amounts = {i.ingredient: i for i in baseline}
    model_ingredients = []
    for ingredient in pool.values():
        row = ingredient.as_dict()
        row["初步周期用量"] = initial_amounts[ingredient.id].quantity if ingredient.id in initial_amounts else 0
        row["数量说明"] = "全部人数与天数的初步 kg/L 用量，可按菜品调整；总预算仍须满足"
        model_ingredients.append(row)
    trace.append(f"ingredient-planner: 初步用量估算 ¥{sum(i.estimated_cost for i in baseline):.2f}，随后按菜品实际用量修订")
    selected = provider or configured_provider()
    source = "离线食材组合"
    if use_llm and (selected.name != "Mock/离线" or getattr(selected, "menu_response", None) is not None):
        feedback = []
        for attempt in range(2):
            try:
                payload = selected.generate_menu(profile, model_ingredients, feedback)
                generated = decode_menu(payload, profile, pool, selected.name)
                feedback = menu_feedback(profile, generated, build_shopping_list(generated))
                meals = generated
                source = selected.name
                trace.append(f"dish-planner: {selected.name} 第{attempt + 1}次生成；工具审核发现 {len(feedback)} 项问题")
                if not feedback:
                    break
            except LLMError as exc:
                feedback = [str(exc)]
                trace.append(f"dish-planner: 第{attempt + 1}次失败：{exc}")
                if attempt == 1:
                    meals = offline_menu(profile, pool)
                    source = "离线食材组合（模型失败回退）"
        if source.startswith("离线"):
            trace.append("fallback: 未采用模型菜品输出，使用已批准食材的离线组合")
    trace.append(f"planner-agent: {source} 安排 {len(meals)} 餐，价格与营养由本地食材表重算")
    evidence = retrieve_evidence("营养 过敏原 预算 菜谱 规划")
    for meal in meals:
        meal.evidence = evidence[:2]
    shopping = build_shopping_list(meals)
    trace.append(f"shopping-agent: aggregated {len(shopping)} ingredients")
    verification = verify_plan(profile, meals, shopping, evidence)
    low_confidence = [c for c in candidates if c.confidence < 0.6]
    if low_confidence:
        verification.uncertainty_warnings.append(
            "图片识别置信度低于0.6，请确认菜品后再将识别结果用于规划"
        )
        verification.passed = False
    trace.append("verification-agent: checked allergies, budget, nutrition and evidence support")
    actual = {i.ingredient: i for i in shopping}
    initial = {i.ingredient: i for i in baseline}
    ingredient_plan = []
    for item in pool.values():
        row = item.as_dict()
        row["初步数量"] = initial[item.id].quantity if item.id in initial else 0
        row["实际采购数量"] = actual[item.id].quantity if item.id in actual else 0
        row["实际费用"] = actual[item.id].estimated_cost if item.id in actual else 0
        ingredient_plan.append(row)
    return PlanResult(meals, shopping, evidence, verification, candidates, trace, ingredient_plan, source)


def plan_meals_from_text(
    text: str,
    provider: LLMProvider | None = None,
    image_path: str | None = None,
) -> PlanResult:
    """Parse and validate natural language, then run ingredient-first planning.

    Parsing failures are raised before planning so callers can offer form input
    without accidentally presenting a plan based on unvalidated model output.
    """
    selected = provider or configured_provider()
    if not text.strip():
        raise LLMError("请输入饮食需求后再解析。")
    profile = selected.parse_user_request(text)
    result = plan_meals(profile, image_path=image_path, provider=selected)
    result.trace.insert(0, f"constraint-agent: {selected.name} parsed and validated UserProfile")
    return result
