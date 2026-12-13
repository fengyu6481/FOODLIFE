"""Live provider smoke test; outputs contain synthetic scenarios only, no keys."""
import json
from io import BytesIO
from pathlib import Path
import tempfile

from PIL import Image, ImageDraw, ImageFont
from food_agent.conversation import ConversationService
from food_agent.storage import Store


def main():
    with tempfile.TemporaryDirectory() as temp:
        service = ConversationService(Store(Path(temp)/"smoke.sqlite3"))
        token = Store.new_token()
        def turn(text, **kwargs):
            result = service.handle_turn(token, text, **kwargs)
            print(json.dumps({"text": text, **result.model_dump()}, ensure_ascii=False), flush=True)
            return result
        assert turn("两个人，一天三餐，总预算120元，无过敏。其中成员1有糖尿病，成员2是小孩。这几天不能吃凉的，先记录要求。").status == "clarify"
        assert turn("预算120元是一天两人的三餐总餐费。成员1没有医生指定的碳水或热量指标，请做一般饮食草案；成员2是8岁小孩，没有已知忌口。不能吃凉的是指两个人今天都只吃温热的，避免凉拌和冷藏后直接食用。请生成菜单。").status == "committed"
        context = service.store.load(token)
        before = context.current()
        if before:
            print(json.dumps({"menu": [m.model_dump() for m in before.meals], "requirements": [r.model_dump() for r in context.requirements], "audit": before.audit.model_dump()}, ensure_ascii=False), flush=True)
            meal = before.meals[1]
            dish = next((d for d in meal.dishes if d.role == "主菜"), meal.dishes[0])
            result = turn(f"只把第1天午餐的{dish.name}换成另一道不同的菜，其他菜品和所有要求保持不变。")
            after = service.store.load(token).current()
            unchanged = all(d.model_dump() == next(x for m in after.meals for x in m.dishes if x.id == d.id).model_dump() for m in before.meals for d in m.dishes if d.id != dish.id)
            print(json.dumps({"exact_replacement": result.status == "committed" and unchanged, "other_dishes_unchanged": unchanged}, ensure_ascii=False), flush=True)
            assert result.status == "committed" and unchanged
            turn("第一天早餐每个成员的热量是多少？不要修改菜单。")
            turn("当前菜单中的菠菜有什么营养价值？", assistant=True)
        image = BytesIO()
        label = Image.new("RGB", (640, 360), "white")
        draw = ImageDraw.Draw(label)
        draw.multiline_text((25, 25), "MILK\nNutrition per 100 ml\nEnergy: 60 kcal\nProtein: 3.0 g\nCarbohydrate: 5.0 g\nFat: 3.0 g", fill="black", font=ImageFont.load_default(size=28), spacing=10)
        label.save(image, format="PNG")
        assert turn("读取包装上的营养标签，记录候选并让我核对，不要直接用于核算。", images=[image.getvalue()]).status == "clarify"
        candidates = service.store.load(token).image_candidates
        print(json.dumps({"image_candidates": candidates}, ensure_ascii=False), flush=True)
        assert candidates
        assert turn("确认图片食材是牛奶200ml", command="update", image_confirmation=[{"ingredient_id": "牛奶", "quantity": 200, "unit": "ml"}]).status == "answered"
        turn("请联网查找儿童一般饮食建议，并说明证据来源及历史资料适用范围。", assistant=True)
        print(json.dumps({"provider_usage": service.provider.usage, "retrieval_notices": service.evidence.notices}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
