import unittest

from pydantic import ValidationError

from food_agent.llm import DeepSeekProvider, LLMError, MockLLMProvider, _decode_profile
from food_agent.models import ParsedUserRequest
from food_agent.pipeline import plan_meals_from_text


class LLMParsingTests(unittest.TestCase):
    def test_standard_request_parses_to_profile(self):
        provider = MockLLMProvider({
            "people": 2, "days": 3, "budget": 120, "allergies": ["鱼类"],
            "max_prep_minutes": 30, "unexpected": "ignored",
        })
        profile = provider.parse_user_request("两人三天，海鲜过敏")
        self.assertEqual((profile.people, profile.days, profile.budget), (2, 3, 120))
        self.assertEqual(profile.allergies, ["鱼类"])
        self.assertEqual(profile.max_prep_minutes, 30)

    def test_missing_fields_keep_defaults(self):
        profile = _decode_profile('{"people": 3}')
        self.assertEqual(profile.people, 3)
        self.assertEqual(profile.days, 1)
        self.assertEqual(profile.budget, 120)
        self.assertEqual(profile.calorie_target, 2000)
        self.assertEqual(profile.protein_target, 60)
        self.assertEqual(profile.allergies, [])

    def test_allergy_words_are_preserved(self):
        profile = MockLLMProvider({"allergies": ["花生过敏", "坚果过敏"]}).parse_user_request("花生和坚果过敏")
        self.assertEqual(profile.allergies, ["花生过敏", "坚果过敏"])

    def test_invalid_json_is_clear_error(self):
        with self.assertRaisesRegex(LLMError, "不是有效 JSON"):
            _decode_profile("not-json")

    def test_out_of_range_fields_are_rejected(self):
        for payload in ({"people": -1}, {"days": 8}, {"budget": -1}, {"max_prep_minutes": 0}):
            with self.subTest(payload=payload), self.assertRaises(LLMError):
                _decode_profile(__import__("json").dumps(payload))

    def test_missing_api_key_fails_without_network(self):
        with self.assertRaisesRegex(LLMError, "未配置 DEEPSEEK_API_KEY"):
            DeepSeekProvider(api_key="").parse_user_request("两个人")

    def test_parse_failure_stops_planning(self):
        class InvalidProvider:
            name = "test"

            def parse_user_request(self, text):
                raise LLMError("invalid response")

        with self.assertRaisesRegex(LLMError, "invalid response"):
            plan_meals_from_text("任意需求", provider=InvalidProvider())

    def test_parsed_request_runs_pipeline_and_records_trace(self):
        provider = MockLLMProvider({"people": 2, "days": 1, "budget": 1000, "allergies": ["坚果"]})
        result = plan_meals_from_text("两个人，坚果过敏", provider=provider)
        self.assertEqual(len(result.meals), 3)
        self.assertGreater(len(result.shopping_list), 0)
        self.assertTrue(any("Mock/离线" in line for line in result.trace))
        self.assertEqual(result.verification.allergy_violations, [])

    def test_schema_rejects_invalid_people(self):
        with self.assertRaises(ValidationError):
            ParsedUserRequest(people=11)


if __name__ == "__main__":
    unittest.main()
