"""Run on the server after loading /etc/food-agent.env."""
import json

from food_agent.llm import DeepSeekProvider
from food_agent.pipeline import plan_meals

provider = DeepSeekProvider()
profile = provider.parse_user_request("两个人，一天，预算120元，海鲜过敏，每餐不超过45分钟")
assert profile.people == 2 and profile.days == 1 and profile.budget == 120
assert profile.allergies
print(json.dumps({"parse": "passed", "people": profile.people, "days": profile.days}, ensure_ascii=False), flush=True)
result = plan_meals(profile, provider=provider, use_llm=True)
print(json.dumps({"source": result.planning_source, "meals": len(result.meals),
                  "hard_constraints_passed": result.verification.passed,
                  "cost": sum(x.estimated_cost for x in result.shopping_list),
                  "trace": result.trace}, ensure_ascii=False), flush=True)
