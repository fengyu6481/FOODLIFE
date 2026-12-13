import sys

from .models import UserProfile
from .pipeline import plan_meals


def main() -> None:
    # Keep the CLI usable in Windows terminals whose legacy code page cannot
    # represent the yen sign or all Chinese punctuation.
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass
    result = plan_meals(UserProfile(people=2, days=1, preferences=["高蛋白"], allergies=["坚果"], budget=120))
    print("食刻智选离线演示")
    for m in result.meals: print(f"{m.day}日{m.meal_type}: {m.recipe.name}")
    print(f"采购预计（CNY）：{sum(x.estimated_cost for x in result.shopping_list):.2f}")
    print("验证：", "通过" if result.verification.passed else "需调整")


if __name__ == "__main__": main()
