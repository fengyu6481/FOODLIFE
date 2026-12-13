import unittest
from food_agent.models import UserProfile
from food_agent.pipeline import plan_meals


class PipelineTests(unittest.TestCase):
    def test_allergy_is_hard_constraint(self):
        result = plan_meals(UserProfile(people=2, allergies=["鱼类", "甲壳类", "坚果"], budget=500))
        self.assertEqual(result.verification.allergy_violations, [])
        for meal in result.meals:
            self.assertTrue(set(meal.recipe.allergens).isdisjoint({"鱼类", "甲壳类", "坚果"}))

    def test_shopping_aggregation_and_trace(self):
        result = plan_meals(UserProfile(people=2, days=2, budget=1000))
        self.assertGreater(len(result.shopping_list), 0)
        self.assertEqual(len(result.meals), 6)
        self.assertGreaterEqual(len(result.trace), 4)

    def test_low_budget_is_reported(self):
        result = plan_meals(UserProfile(people=10, days=7, budget=1))
        self.assertTrue(result.verification.budget_exceeded)
        self.assertFalse(result.verification.passed)

    def test_unknown_image_requires_confirmation(self):
        result = plan_meals(UserProfile(budget=500), image_path="unknown-food.jpg")
        self.assertEqual(result.dish_candidates[0].confidence, 0.25)
        self.assertFalse(result.verification.passed)
        self.assertTrue(result.verification.uncertainty_warnings)

    def test_food_restriction_is_hard_constraint(self):
        result = plan_meals(UserProfile(people=2, days=3, allergies=["不吃牛肉"], budget=1000))
        self.assertTrue(all("牛肉" not in meal.recipe.name and "牛肉" not in meal.recipe.ingredients for meal in result.meals))
        self.assertEqual(result.verification.allergy_violations, [])


if __name__ == "__main__": unittest.main()
