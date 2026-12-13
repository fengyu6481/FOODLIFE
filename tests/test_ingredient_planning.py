import unittest
import os
from pathlib import Path
from unittest.mock import patch

from food_agent.ingredients import select_ingredients
from food_agent.llm import MockLLMProvider, LLMError
from food_agent.menu_generation import decode_menu, offline_menu
from food_agent.models import UserProfile
from food_agent.pipeline import plan_meals


def fixture(profile, ingredients, feedback=None):
    pool = select_ingredients(profile)
    return {"meals": [{"day": m.day, "meal_type": m.meal_type,
                        "name": m.recipe.name, "cuisine": m.recipe.cuisine,
                        "ingredients": m.recipe.ingredients,
                        "prep_minutes": m.recipe.prep_minutes,
                        "steps": m.recipe.steps} for m in offline_menu(profile, pool)]}


class IngredientPlanningTests(unittest.TestCase):
    def test_restrictions_filter_raw_materials(self):
        pool = select_ingredients(UserProfile(allergies=["牛肉", "海鲜", "大豆", "坚果"]))
        self.assertFalse(set(pool) & {"牛肉", "虾仁", "鲈鱼", "三文鱼", "豆腐", "黄豆", "坚果"})

    def test_beef_does_not_exclude_milk(self):
        self.assertIn("牛奶", select_ingredients(UserProfile(allergies=["不吃牛肉"])))

    def test_chicken_restriction_keeps_eggs(self):
        self.assertIn("鸡蛋", select_ingredients(UserProfile(allergies=["不吃鸡肉"], budget=30)))

    def test_vegan_filters_animals_and_dairy(self):
        pool = select_ingredients(UserProfile(preferences=["纯素"]))
        self.assertFalse(set(pool) & {"鸡胸肉", "鸡腿肉", "牛肉", "鸡蛋", "牛奶", "酸奶", "虾仁", "金枪鱼"})

    def test_preferences_change_real_ingredients_or_methods(self):
        base = plan_meals(UserProfile(days=3), use_llm=False)
        light = plan_meals(UserProfile(days=3, preferences=["清淡"]), use_llm=False)
        west = plan_meals(UserProfile(days=3, preferences=["西式"]), use_llm=False)
        self.assertNotEqual([m.recipe.name for m in base.meals], [m.recipe.name for m in light.meals])
        self.assertNotEqual([m.recipe.ingredients for m in base.meals], [m.recipe.ingredients for m in west.meals])
        self.assertLess(sum(m.recipe.ingredients.get("橄榄油", 0) for m in light.meals),
                        sum(m.recipe.ingredients.get("橄榄油", 0) for m in base.meals))

    def test_budget_affects_food_selection(self):
        cheap = plan_meals(UserProfile(days=3, budget=60), use_llm=False)
        rich = plan_meals(UserProfile(days=3, budget=500), use_llm=False)
        self.assertNotEqual([m.recipe.ingredients for m in cheap.meals], [m.recipe.ingredients for m in rich.meals])
        self.assertLess(sum(i.estimated_cost for i in cheap.shopping_list), sum(i.estimated_cost for i in rich.shopping_list))

    def test_multiday_not_same_three_meals(self):
        result = plan_meals(UserProfile(days=7, budget=500), use_llm=False)
        days = [tuple(m.recipe.name for m in result.meals if m.day == d) for d in range(1, 8)]
        self.assertEqual(len(set(days)), 7)
        self.assertEqual(len(result.meals), 21)

    def test_model_menu_drives_pipeline_with_calculated_nutrition(self):
        profile = UserProfile(days=3, allergies=["牛肉", "海鲜"])
        result = plan_meals(profile, provider=MockLLMProvider(menu_response=fixture))
        self.assertEqual(result.planning_source, "Mock/离线")
        self.assertTrue(result.ingredient_plan)
        for m in result.meals:
            pool = select_ingredients(profile)
            kcal = sum(pool[i].nutrition[0] * amount / 100 for i, amount in m.recipe.ingredients.items())
            self.assertAlmostEqual(m.recipe.calories, kcal, places=0)
            self.assertNotIn("牛肉", m.recipe.ingredients)

    def test_forbidden_food_missing_meal_and_invalid_json_rejected(self):
        profile = UserProfile(allergies=["牛肉"])
        pool = select_ingredients(profile)
        data = fixture(profile, [])
        for payload in ("invalid", {"meals": data["meals"][:2]}):
            with self.assertRaises(LLMError):
                decode_menu(payload, profile, pool, "test")
        data["meals"][0]["ingredients"]["牛肉"] = 100
        with self.assertRaisesRegex(LLMError, "未批准"):
            decode_menu(data, profile, pool, "test")

    def test_invalid_model_returns_explicit_safe_fallback(self):
        result = plan_meals(UserProfile(allergies=["牛肉"]), provider=MockLLMProvider(menu_response="invalid"))
        self.assertIn("失败回退", result.planning_source)
        self.assertTrue(any("失败" in line for line in result.trace))
        self.assertTrue(all("牛肉" not in m.recipe.ingredients for m in result.meals))

    def test_timeout_returns_safe_fallback(self):
        def timeout(*args):
            raise LLMError("调用 DeepSeek 失败或超时")
        result = plan_meals(UserProfile(), provider=MockLLMProvider(menu_response=timeout))
        self.assertIn("失败回退", result.planning_source)

    def test_second_attempt_receives_tool_feedback(self):
        calls = []
        def generate(profile, ingredients, feedback):
            calls.append(feedback)
            payload = fixture(profile, ingredients)
            if len(calls) == 1:
                payload["meals"] = payload["meals"][:2]
            return payload
        result = plan_meals(UserProfile(), provider=MockLLMProvider(menu_response=generate))
        self.assertEqual(len(calls), 2)
        self.assertTrue(calls[1])
        self.assertEqual(len(result.meals), 3)

    def test_impossible_time_not_falsely_passed(self):
        result = plan_meals(UserProfile(max_prep_minutes=1), use_llm=False)
        self.assertFalse(result.verification.passed)

    def test_ui_confirm_generation_persistence_and_invalidation(self):
        from streamlit.testing.v1 import AppTest
        with patch.dict(os.environ, {"FOOD_AGENT_LEGACY_UI": "1"}), patch("food_agent.llm.configured_provider", return_value=MockLLMProvider()):
            at = AppTest.from_file(str(Path(__file__).resolve().parent.parent/"app.py"), default_timeout=15).run()
            self.assertFalse(at.exception)
            at.multiselect(key="allergies").set_value(["牛肉"]).run()
            at.button[-1].click().run()
            self.assertFalse(at.exception)
            result = at.session_state["plan_result"]
            self.assertFalse(any("牛肉" in m.recipe.ingredients for m in result.meals))
            at.run()
            self.assertEqual(len(at.dataframe), 3)
            at.number_input(key="budget").set_value(80.0).run()
            self.assertNotIn("plan_result", at.session_state)

    def test_ui_parse_sync_then_model_generation(self):
        from streamlit.testing.v1 import AppTest
        provider = MockLLMProvider({"days": 3, "allergies": ["牛肉"], "preferences": ["清淡"]}, menu_response=fixture)
        with patch.dict(os.environ, {"FOOD_AGENT_LEGACY_UI": "1"}), patch("food_agent.llm.configured_provider", return_value=provider):
            at = AppTest.from_file(str(Path(__file__).resolve().parent.parent/"app.py"), default_timeout=15).run()
            at.text_area[0].set_value("三天，不吃牛肉，清淡").run()
            at.button[0].click().run()
            self.assertEqual(at.multiselect(key="allergies").value, ["牛肉"])
            at.checkbox[0].set_value(False).run()
            at.button[-1].click().run()
            self.assertFalse(at.exception)
            self.assertEqual(len(at.session_state["plan_result"].meals), 9)
            at.text_area[0].set_value("不吃鸡肉").run()
            self.assertTrue(at.button[-1].disabled)


if __name__ == "__main__":
    unittest.main()
