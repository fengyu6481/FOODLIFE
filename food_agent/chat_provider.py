"""DeepSeek text/vision provider with explicit prompt loading and read-only tools."""
from __future__ import annotations

import base64
from io import BytesIO
import json
import os
from pathlib import Path
import warnings

from PIL import Image, ImageOps
from pydantic import ValidationError

from .domain import Decision, IngredientSelection, MenuProposal, ReplacementProposal, SemanticReview, PlanExplanation
from .llm import LLMError


PROMPTS = Path(__file__).parent / "prompts"


def planning_food(item):
    """Keep full provenance in the repository/audit, not repeated in every prompt."""
    return {'id':item.id,'name':item.name or item.id,'category':item.category,'group':item.group,
        'amount_unit':item.amount_unit,'price':item.price,'price_unit':item.unit,
        'nutrition':item.nutrition,'allergens':item.allergens,'status':item.status}


def prompt(name):
    return (PROMPTS / "domain.md").read_text(encoding="utf-8")+"\n"+(PROMPTS / (name+".md")).read_text(encoding="utf-8")


def image_content(data: bytes) -> dict:
    if len(data) > 2*1024*1024:
        raise ValueError("每张图片最多2MB。")
    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        try:
            with Image.open(BytesIO(data)) as source:
                if source.format not in ("JPEG", "PNG", "WEBP", "GIF") or source.width*source.height > 20_000_000:
                    raise ValueError("不支持的图片格式或分辨率过大。")
                source.seek(0)
                image = ImageOps.exif_transpose(source).convert("RGB")
                image.thumbnail((1600, 1600))
                clean = Image.new("RGB", image.size)
                clean.paste(image)
                output = BytesIO()
                clean.save(output, format="JPEG", quality=85)
        except (OSError, Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
            raise ValueError("无法解码图片或图片分辨率过大。") from exc
    return {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,"+base64.b64encode(output.getvalue()).decode("ascii")}}


class DeepSeekChatProvider:
    name = "DeepSeek"

    def __init__(self, api_key=None, model=None, client=None, vision_client=None):
        self.api_key = api_key if api_key is not None else os.getenv("DEEPSEEK_API_KEY", "")
        self.model = model or os.getenv("DEEPSEEK_CHAT_MODEL", "deepseek-flash")
        self.vision_model = os.getenv("DEEPSEEK_VISION_MODEL", "deepseek-flash")
        self.client = client
        self.vision_client = vision_client
        self.base_url = os.getenv('DEEPSEEK_BASE_URL', 'https://api.deepseek.com')
        self.usage = {"input_tokens": 0, "output_tokens": 0, "calls": 0}

    def complete(self, messages, *, structured=False, tools=None, model=None):
        if not self.api_key and self.client is None:
            raise LLMError("未配置 DeepSeek 密钥；可以查看历史或使用侧边栏的离线基础演示。")
        try:
            if self.client is None:
                from openai import OpenAI
                self.client = OpenAI(api_key=self.api_key, base_url=self.base_url, timeout=60, max_retries=0)
            kwargs = dict(model=model or self.model, messages=messages, max_tokens=14000,
                          temperature=.3,
                          extra_body={"thinking": {"type": "disabled"}})
            if structured:
                kwargs["response_format"] = {"type": "json_object"}
            if tools:
                kwargs["tools"] = tools
            response = self.client.chat.completions.create(**kwargs)
            self.usage["calls"] += 1
            if response.usage:
                self.usage["input_tokens"] += response.usage.prompt_tokens
                self.usage["output_tokens"] += response.usage.completion_tokens
            if response.choices[0].finish_reason == "length":
                raise LLMError("模型输出达到长度上限，本次未覆盖原方案；请缩短规划天数后重试。")
            return response.choices[0].message
        except LLMError:
            raise
        except Exception as exc:
            raise LLMError("DeepSeek 请求失败或超时，本次未覆盖已保存方案，请稍后重试。") from exc

    def structured(self, name, payload, schema):
        messages = [{"role": "system", "content": prompt(name)+"\n输出必须满足JSON Schema："+json.dumps(schema.model_json_schema(), ensure_ascii=False)},
                    {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}]
        for attempt in range(2):
            message = self.complete(messages, structured=True)
            try:
                return schema.model_validate_json(message.content or "")
            except ValidationError as exc:
                if attempt:
                    raise LLMError("模型结构化输出未通过校验："+str(exc)[:700]) from exc
                messages.extend([{"role": "assistant", "content": message.content or "{}"},
                    {"role": "user", "content": "仅修复JSON Schema错误，不改变用户要求："+str(exc)[:1500]}])

    def interpret(self, context, text):
        current = context.current()
        state = {"settings": context.settings.model_dump(), "members": [m.model_dump() for m in context.members],
                 "requirements": [r.model_dump() for r in context.requirements], "pending_questions": context.pending_questions,
                 "pending_action": context.pending_action, "image_candidates": context.image_candidates,
                 "current_menu": [m.model_dump() for m in current.meals] if current else None,
                 "recent_messages": [m.model_dump() for m in context.messages[-16:]], "text": text}
        existing = {r.id for r in context.requirements}
        for attempt in range(2):
            decision = self.structured("understanding", state, Decision)
            if set(decision.remove_requirement_ids+decision.resolve_requirement_ids) <= existing:
                return decision
            state["validation_feedback"] = "remove_requirement_ids和resolve_requirement_ids只允许引用当前已有要求的id。已有id为"+json.dumps(sorted(existing))+"。本轮新增要求不需要放入这两个列表。请修复，保留用户全部信息。"
        raise LLMError("模型引用了不存在的要求，原状态保留，请重试。")

    def coordinate(self, context, text, settings_patch):
        state = {"settings": context.settings.model_dump(), "requested_form_changes": settings_patch, "selected_member_ids": context.selected_member_ids,
            "members": [m.model_dump() for m in context.members],
            "requirements": [r.model_dump() for r in context.requirements],
            "pending_questions": context.pending_questions, "pending_action": context.pending_action,
            "planning_assumptions": context.planning_assumptions,
            "image_candidates": context.image_candidates,
            "current_menu": [m.model_dump() for m in context.current().meals] if context.current() else None,
            "recent_messages": [m.model_dump() for m in context.messages[-20:]], "text": text}
        existing = {r.id for r in context.requirements}
        for attempt in range(2):
            decision = self.structured("planner", state, Decision)
            if set(decision.remove_requirement_ids+decision.resolve_requirement_ids) <= existing:
                return decision
            state["validation_feedback"] = "只能解析已有要求ID："+json.dumps(sorted(existing), ensure_ascii=False)
        raise LLMError("模型引用了不存在的要求，原状态保留，请重试。")

    def refine_ingredients(self, context, ingredients, evidence, feedback):
        return self.select_ingredients(context, ingredients, evidence, feedback=feedback)

    def explain_plan(self, context, revision):
        return self.structured("explanation", {
            "settings": context.settings.model_dump(), "assumptions": context.planning_assumptions,
            "requirements": [r.model_dump() for r in context.requirements],
            "recent_requests": [m.content for m in context.messages[-8:] if m.role == "user"],
            "audited_plan": revision.model_dump(mode="json")}, PlanExplanation)

    def propose(self, context, ingredients, evidence, feedback, target=None):
        current = context.current()
        payload = {"context": {"settings": context.settings.model_dump(), "members": [m.model_dump() for m in context.members],
                               "requirements": [r.model_dump() for r in context.requirements], "confirmed_images": context.confirmed_images, "assumptions": context.planning_assumptions},
                   "approved_ingredients": [planning_food(i) for i in ingredients.values()],
                   "evidence": [e.model_dump() for e in evidence], "feedback": feedback,
                   "latest_request": context.messages[-1].content if context.messages else "按照已确认需求规划"}
        payload['requested_recipe_hints'] = getattr(self, 'requested_recipe_hints', [])
        if feedback and getattr(self,'previous_attempt',None):
            payload['previous_attempt_to_repair'] = self.previous_attempt
        from .food_database import FoodCatalog, demo_mode
        if not demo_mode():
            payload["database_recipe_candidates"] = FoodCatalog().recipe_candidates(ingredients, query=payload["latest_request"])
            payload["recipe_policy"] = "候选配料为整份用量，先除servings再按每位成员设置；不得遗漏油盐或改变食材单位。优先复用数据库菜谱；缺少价格或营养时仍可采用，但必须保留缺口并让程序标记成本/营养不完整。可调整配方，调整后必须重算。"
        if target:
            payload["target_dish"] = target.model_dump()
            payload["current_menu"] = [m.model_dump() for m in current.meals]
            payload["latest_request"] = context.messages[-1].content
            system = prompt("planning")+"\n"+(PROMPTS/"replacement.md").read_text(encoding="utf-8")
            messages = [{"role": "system", "content": system+"\nSchema:"+json.dumps(ReplacementProposal.model_json_schema(), ensure_ascii=False)},
                        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}]
            try:
                return ReplacementProposal.model_validate_json(self.complete(messages, structured=True).content or "").dish
            except ValidationError as exc:
                raise LLMError("替代菜品结构校验失败："+str(exc)[:500]) from exc
        return self.structured("planning", payload, MenuProposal).meals

    def select_ingredients(self, context, ingredients, evidence, feedback=None):
        payload = {"settings": context.settings.model_dump(),
                   "members": [m.model_dump() for m in context.members],
                   "requirements": [r.model_dump() for r in context.requirements],
                   "assumptions": context.planning_assumptions, "previous_audit_feedback": feedback or [],
                   "latest_request": context.messages[-1].content if context.messages else '',
                   "requested_recipe_hints": getattr(self, 'requested_recipe_hints', []),
                   "available_database_ingredients": [planning_food(item) for item in ingredients.values()],
                   "evidence": [e.model_dump() for e in evidence]}
        selection = self.structured("ingredients", payload, IngredientSelection)
        unknown = set(selection.ingredient_ids) - set(ingredients)
        self.ingredient_selection_notes = (["候选筛选中未定义的食材ID已排除，未作猜测绑定："+'、'.join(sorted(unknown))] if unknown else [])
        chosen = {name:ingredients[name] for name in dict.fromkeys(selection.ingredient_ids) if name in ingredients}
        for hint in getattr(self,'requested_recipe_hints',[]):
            for row in hint.get('ingredients',[]):
                if row['ingredient_id'] in ingredients:
                    chosen[row['ingredient_id']] = ingredients[row['ingredient_id']]
        if not chosen:
            raise LLMError('模型没有选出任何有效且安全的食材ID。')
        return chosen

    def recognize(self, images, ingredients, text=""):
        if len(images) > 3:
            raise ValueError("每条消息最多3张图片。")
        # Decode all files before any external call. Filenames are never used
        # for recognition and raw image data is not persisted in conversations.
        blocks = [image_content(data) for data in images]
        key = os.getenv('DEEPSEEK_VISION_API_KEY', '').strip()
        if not key and self.vision_client is None:
            raise LLMError('识图服务尚未配置专用密钥。')
        vision = DeepSeekChatProvider(api_key=key, model=self.vision_model, client=self.vision_client)
        vision.base_url = os.getenv('DEEPSEEK_VISION_BASE_URL', 'https://api.deepseek.com')
        message = vision.complete([{"role": "system", "content": prompt("vision")},
            {"role": "user", "content": [{"type": "text", "text": json.dumps({"user_text": text, "ingredient_ids": [i.id for i in ingredients]}, ensure_ascii=False)}]+blocks}],
            structured=True, model=self.vision_model)
        try:
            payload = json.loads(message.content or "")
            if not isinstance(payload, dict) or not isinstance(payload.get("candidates"), list):
                raise ValueError()
            candidates = payload["candidates"][:20]
            for row in candidates:
                if not isinstance(row, dict) or not isinstance(row.get("label"), str):
                    raise ValueError()
            return candidates, str(payload.get("question", "请确认候选食材及数量。"))
        except (ValueError, TypeError) as exc:
            raise LLMError("图片识别返回格式无效，请用文字描述食材。") from exc

    def review(self, context, meals, evidence):
        return self.structured("review", {"assumptions": context.planning_assumptions, "settings": context.settings.model_dump(), "requirements": [r.model_dump() for r in context.requirements],
            "members": [m.model_dump() for m in context.members], "meals": [m.model_dump() for m in meals],
            "latest_request": context.messages[-1].content if context.messages else "按照已确认要求生成菜单",
            "previous_menu": [m.model_dump() for m in context.current().meals] if context.current() else None,
            "evidence": [e.model_dump() for e in evidence]}, SemanticReview)

    def answer_assistant(self, context, text, evidence, dispatch):
        return self.answer(context, text, evidence, dispatch, seed_plan=False)

    def answer(self, context, text, evidence, dispatch, *, seed_plan=True):
        tools = [{"type": "function", "function": {"name": name, "description": description,
                    "parameters": {"type": "object", "properties": properties, "additionalProperties": False}}}
                 for name, description, properties in [
                     ("current_plan", "读取当前菜单、需求及核算结果", {}),
                     ("ingredient", "查询食材每100g/ml营养和来源", {"name": {"type": "string"}}),
                     ("meal_nutrition", "查询指定天、餐次、成员的工具核算", {"day": {"type": "integer"}, "meal_type": {"type": "string"}, "member_id": {"type": "string"}}),
                 ]]
        messages = [{"role": "system", "content": prompt("answer")},
                    {"role": "user", "content": json.dumps({"question": text, "context": {"members": [m.model_dump() for m in context.members],
                      "requirements": [r.model_dump() for r in context.requirements]},
                      "recent_dialogue": [m.model_dump() for m in context.messages[-10:]], "evidence": [e.model_dump() for e in evidence]}, ensure_ascii=False)}]
        # Keep the planner's initial observation; the side assistant requests
        # menu tools only when relevant to the user's actual question.
        if seed_plan:
            messages.append({"role": "assistant", "content": None, "tool_calls": [{"id": "initial-plan", "type": "function", "function": {"name": "current_plan", "arguments": "{}"}}]})
            messages.append({"role": "tool", "tool_call_id": "initial-plan", "content": json.dumps(dispatch("current_plan", {}), ensure_ascii=False)})
        for _ in range(3):
            message = self.complete(messages, tools=tools)
            if not message.tool_calls:
                return message.content or "请进一步说明要查询的成员、菜品或餐次。"
            messages.append(message.model_dump(exclude_none=True))
            for call in message.tool_calls[:4]:
                try:
                    args = json.loads(call.function.arguments)
                    value = dispatch(call.function.name, args)
                except (ValueError, TypeError, KeyError):
                    value = {"error": "工具参数或工具名称无效"}
                messages.append({"role": "tool", "tool_call_id": call.id, "content": json.dumps(value, ensure_ascii=False)})
            if len(message.tool_calls) > 4:
                return "查询次数过多，请缩小问题范围；当前方案没有修改。"
        return "本次查询达到工具调用上限，请明确要查看的成员、日期与餐次；当前方案没有修改。"
