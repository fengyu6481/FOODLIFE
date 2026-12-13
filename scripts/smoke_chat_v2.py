"""Live regression for the reported two-turn conversation; synthetic users only."""
import json
from pathlib import Path
import tempfile

from food_agent.conversation import ConversationService
from food_agent.storage import Store


def main():
    with tempfile.TemporaryDirectory() as folder:
        service = ConversationService(Store(Path(folder)/"test.sqlite3"))
        token = Store.new_token()
        result = service.handle_turn(token, "根据当前参数生成三天菜单，不能出现海鲜。", command="plan",
            settings_patch={"people": 2, "days": 3, "budget": 300, "allergies": ["海鲜"]})
        print(json.dumps({"text": "根据当前参数生成三天菜单，不能出现海鲜。", **result.model_dump()}, ensure_ascii=False), flush=True)
        context = service.store.load(token)
        assert result.status == "committed", result.reply
        assert context.settings.days == 3 and context.settings.allergies == ["海鲜"]
        revision = context.current()
        assert len(revision.meals) == 9
        assert {meal.day for meal in revision.meals} == {1, 2, 3}
        shopping_names = {row["食材"] for row in revision.audit.shopping}
        assert not {"鲈鱼", "三文鱼", "金枪鱼", "虾仁", "虾皮"}.intersection(shopping_names)
        answer = service.handle_turn(token, "第三天早餐全家的总热量是多少？简短回答。")
        assert service.store.load(token).current_revision_id == revision.id
        assert answer.status == "answered", answer.reply
        print(json.dumps({"question_answer": answer.model_dump(), "requirements": [r.model_dump() for r in context.requirements],
            "members": [m.model_dump() for m in context.members], "usage": service.provider.usage}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
