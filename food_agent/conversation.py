"""Application-owned state machine. All writes pass the same audit and CAS lease."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict
import json
import math
import time

from .chat_provider import DeepSeekChatProvider
from .domain import (Decision, Member, Message, PlanRevision, Requirement,
                     Settings, TurnResult, uid)
from .knowledge import EvidenceProvider, IngredientRepository, SearchProvider
from .llm import LLMError
from .plan_tools import allowed_pool, audit_plan, legacy_profile, split_legacy
from .storage import SessionBusy, Store
from .planner_dialogue import prepare as prepare_planner, apply_defaults, render_plan


class ConversationService:
    def __init__(self, store=None, provider=None, evidence=None):
        self.store = store or Store()
        self.provider = provider or DeepSeekChatProvider()
        self.repository = IngredientRepository(self.store)
        self.evidence = evidence or EvidenceProvider(self.store, SearchProvider())

    def _clear_optional_medical_questions(self, context):
        """Medical advice is an optional refinement of an everyday meal plan."""
        insists_on_prescription = any(any(term in m.content for term in ("按医嘱", "按医生给的指标", "按医生规定的指标"))
                                      for m in context.messages if m.role == "user" and not any(t in m.content for t in ("没有医嘱", "无医嘱", "不需要医嘱")))
        if insists_on_prescription:
            return
        context.pending_questions = [q for q in context.pending_questions if not any(t in q for t in ("医嘱", "医生", "营养师"))]
        for r in context.requirements:
            health_background = r.rule in ("background", "other") and any(t in r.original+r.interpretation for t in ("糖尿病", "胆固醇", "血脂", "血压", "医嘱"))
            qualitative = any(t in r.original for t in ("低胆固醇", "胆固醇含量要低", "胆固醇要低", "胆固醇低", "少油", "少盐", "低脂", "少糖"))
            if health_background or qualitative:
                r.status = "confirmed"
                r.check = "unverified" if r.rule == "background" else "semantic"

    def _apply(self, context, decision, message):
        if decision.intent in ("question", "undo"):
            if decision.settings_patch or decision.member_updates or decision.requirements or decision.remove_requirement_ids:
                raise ValueError("问答或撤销不能同时修改需求，请分开发送。")
            return
        if decision.remove_member_ids:
            removed = set(decision.remove_member_ids)
            if not removed < {m.id for m in context.members}:
                raise ValueError("请选择已有成员，且至少保留一位用餐成员。")
            context.members = [m for m in context.members if m.id not in removed]
            context.settings.people = len(context.members)
            kept = []
            for requirement in context.requirements:
                if requirement.member_ids:
                    requirement.member_ids = [mid for mid in requirement.member_ids if mid not in removed]
                    if not requirement.member_ids:
                        continue
                kept.append(requirement)
            context.requirements = kept
        if decision.settings_patch:
            context.settings = Settings.model_validate({**context.settings.model_dump(), **decision.settings_patch})
        count = context.settings.people
        if count < len(context.members):
            removed = context.members[count:]
            if any(m.background or m.allergies for m in removed) or any(set(r.member_ids) & {m.id for m in removed} for r in context.requirements):
                raise ValueError("减少人数会移除带有特殊要求的成员，请先明确要移除的成员及相关要求。")
            context.members = context.members[:count]
        while len(context.members) < count:
            index = len(context.members)+1
            prefix = "guest" if context.selected_member_ids is not None else "member"
            while f"{prefix}-{index}" in {m.id for m in context.members}:
                index += 1
            context.members.append(Member(id=f"{prefix}-{index}", name=f"用餐者{index}（未建档）" if prefix == "guest" else f"成员{index}"))
        if context.selected_member_ids is not None:
            context.selected_member_ids = [mid for mid in context.selected_member_ids if mid in {m.id for m in context.members}]
        members = {m.id: m for m in context.members}
        for update in decision.member_updates:
            if update.id not in members:
                raise ValueError("需求更新引用了不存在的成员，请明确成员。")
            changes = update.model_dump(exclude_unset=True, exclude={"id"})
            updated = Member.model_validate({**members[update.id].model_dump(), **changes})
            context.members = [updated if m.id == updated.id else m for m in context.members]
        existing_ids = {r.id for r in context.requirements}
        if set(decision.resolve_requirement_ids + decision.remove_requirement_ids) - existing_ids:
            raise ValueError("不能修改不存在的特殊要求。")
        context.requirements = [r for r in context.requirements if r.id not in decision.remove_requirement_ids]
        for r in context.requirements:
            if r.id in decision.resolve_requirement_ids:
                r.status = "confirmed"
        for requirement in decision.requirements:
            if set(requirement.member_ids) - set(members):
                raise ValueError("特殊要求引用了不存在的成员。")
            previous = next((r for r in context.requirements if r.id == requirement.id), None)
            if previous:
                # A clarification refines the same requirement rather than
                # duplicating it or extending its scope unnoticed.
                requirement.source_message = previous.source_message
                context.requirements = [r for r in context.requirements if r.id != requirement.id]
            if requirement.rule == "warm" and "不能吃凉" in requirement.original and not any(w in message.content for w in ("温热", "温的", "凉拌", "冷藏", "冰镇")):
                requirement.status = "needs_clarification"
                context.pending_questions.append("不能吃凉的是要求食用时温热、避免凉拌和冷藏，还是指其他含义？")
            requirement.source_message = message.id
            if requirement.rule in ("background", "other"):
                requirement.check = "unverified" if requirement.rule == "background" else "semantic"
            context.requirements.append(requirement)
        # Retain otherwise unmapped requirement prose; no silent schema drop.
        if decision.intent == "update" and not (decision.requirements or decision.member_updates or decision.settings_patch or decision.resolve_requirement_ids or decision.confirmed_images):
            context.requirements.append(Requirement(original=message.content, interpretation="尚未映射的新要求，需在规划中解释与核验", source_message=message.id))
        context.pending_questions = list(decision.questions) if decision.questions or decision.questions_resolved else context.pending_questions
        self._clear_optional_medical_questions(context)
        for member in context.members:
            if any(word in " ".join(member.background) for word in ("小孩", "儿童")) and member.age is None:
                question = f"{member.name}的小孩年龄是多少，有哪些已知忌口？"
                if not any("年龄" in q or "几岁" in q for q in context.pending_questions):
                    context.pending_questions.append(question)
        for requirement in context.requirements:
            if requirement.status == "needs_clarification" and not context.pending_questions:
                context.pending_questions.append("请确认这一要求的具体含义："+requirement.original)
        if decision.confirmed_images:
            catalog = {i.id: i for i in self.repository.all()}
            confirmed = []
            for record in decision.confirmed_images:
                name, amount = record.get("ingredient_id"), record.get("quantity")
                if name not in catalog:
                    raise ValueError("图片食材尚未映射到有核算数据的记录，请更正名称或选择替代。")
                if isinstance(amount, bool) or not isinstance(amount, (float, int)) or not math.isfinite(amount) or not 0 < amount <= 100000:
                    raise ValueError("请为确认的图片食材提供有效数量。")
                if record.get("unit") != catalog[name].amount_unit:
                    raise ValueError("图片食材数量须使用数据库的 g/ml 单位。")
                confirmed.append({"ingredient_id": name, "quantity": amount, "unit": record["unit"], "use": "prefer"})
            context.confirmed_images = confirmed
            context.image_candidates = []

    def _query(self, context, text, question=False):
        topics = [text] if question else ["家庭 膳食 规划"]
        all_text = text if question else text+" ".join(r.original+" "+r.interpretation for r in context.requirements)
        for term in ("糖尿病", "胆固醇", "血脂", "血压", "儿童", "小孩", "温热", "过敏", "营养", "烹饪", "保存"):
            if term in all_text:
                topics.append(term)
        for record in self.repository.all():
            if record.id in text:
                topics.append(record.id)
        return " ".join(topics)[:100], any(t in all_text for t in ("糖尿病", "胆固醇", "血脂", "血压", "儿童", "小孩", "疾病"))

    def _conversation_reply(self, context, decision):
        """Use the model's acknowledgment; only validated questions can block."""
        reply = decision.reply.strip()
        # A stale model question must not reintroduce a removed prerequisite.
        if not any(any(t in q for t in ("医嘱", "医生", "营养师")) for q in context.pending_questions):
            if any(t in reply for t in ("医嘱", "医生", "营养师")):
                reply = ""
        if context.pending_questions:
            questions = "\n".join("- "+q for q in context.pending_questions)
            return TurnResult(reply=(reply+"\n" if reply else "")+questions, status="clarify")
        return TurnResult(reply=reply or "已记下你的要求，可以继续补充或生成菜单。")

    def dispatch(self, context, name, arguments):
        revision = context.current()
        if name == "current_plan":
            return {"settings": context.settings.model_dump(), "members": [m.model_dump() for m in context.members],
                    "requirements": [r.model_dump() for r in context.requirements],
                    "plan": revision.model_dump() if revision else None,
                    "note": "这是已保存的计算快照，不随食品库更新重算；当前要求可能比该版本新，以context_snapshot识别差异。"}
        if name == "ingredient":
            target = arguments.get("name", "")
            try:
                target = self.repository.resolve(target)
            except ValueError as exc:
                return {"error": str(exc), "records": []}
            return {"records": [i.as_dict() for i in self.repository.all() if i.id == target], "basis": "每100g或100ml，按条目用量单位和生熟状态；未知不是0"}
        if name == "meal_nutrition":
            if not revision:
                return {"error": "当前没有菜单"}
            day, meal_type, mid = arguments.get("day"), arguments.get("meal_type"), arguments.get("member_id")
            meals = [m for m in revision.meals if (day is None or m.day == day) and (not meal_type or m.meal_type == meal_type)]
            rows = [{"day": m.day, "meal_type": m.meal_type, "members": {k: v for k, v in revision.audit.meal_nutrition[m.id].items() if not mid or mid == k}} for m in meals]
            return {"rows": rows, "columns": ["kcal", "protein_g", "carbs_g", "fat_g"], "note": "各成员实际份量的估算，全家值须相加"}
        raise ValueError("工具不在只读白名单")

    def _target(self, context, decision):
        current = context.current()
        if not current:
            return None, "请先生成菜单，再指定要替换的菜品。"
        matches = [(meal, dish) for meal in current.meals for dish in meal.dishes
                   if (not decision.target_dish_id or dish.id == decision.target_dish_id)
                   and (not decision.target_name or decision.target_name in dish.name)
                   and (not decision.target_day or meal.day == decision.target_day)
                   and (not decision.target_meal or meal.meal_type == decision.target_meal)]
        if not (decision.target_dish_id or decision.target_name):
            return None, "请说明要替换的菜名或菜品ID。"
        if len(matches) != 1:
            if matches:
                return None, "有多道匹配菜品，请指定："+"；".join(f"第{m.day}天{m.meal_type} {d.name}（{d.id}）" for m, d in matches)
            return None, "没有找到该菜品，请从当前菜单指定菜名或菜品ID。"
        return matches[0][1], None

    def _plan(self, context, text, decision, trace, offline=False, planner_mode=False):
        # Estimates belong to one saved plan, never to another user's request.
        self.repository.use_snapshot(context.current() if decision.intent == 'replace' else None)
        target = None
        if decision.intent == "replace":
            target, question = self._target(context, decision)
            if question:
                context.pending_action = decision.model_dump()
                return TurnResult(reply=question, status="clarify")
        if context.pending_questions:
            return self._conversation_reply(context, decision)
        if context.image_candidates:
            return TurnResult(reply="图片识别还只是候选，请先确认食材映射与 g/ml 数量，或明确取消图片。", status="clarify")
        trace.append("retrieve")
        query, health = self._query(context, text)
        evidence = self.evidence.retrieve(query, explicit_web=decision.needs_web, health=health)
        if target:
            # Untouched dishes keep citations into the saved revision. Retrieval
            # is query-dependent, so retain those records for the combined menu.
            # Current retrieval wins on duplicate IDs; unknown IDs still fail.
            evidence = list({e.id: e for e in [*context.current().evidence, *evidence]}.values())
        discovery_notes = []
        if not offline and hasattr(self.provider, 'structured'):
            from .recipe_discovery import discover
            trace.append('discover_requested_recipes')
            try:
                _, discovered, discovery_notes = discover(self.provider, self.evidence, self.repository, context, text)
                evidence = list({e.id: e for e in [*evidence, *discovered]}.values())
            except (LLMError, ValueError) as exc:
                trace.append('recipe_discovery_unavailable:'+str(exc)[:200])
                return TurnResult(reply='指定菜品的配方暂未整理完整，请重试；为避免遗漏主料、少算营养和费用，本次未保存新菜单，原方案保留。',
                                  status='rejected')
        pool = allowed_pool(context, self.repository)
        if hasattr(self.provider, 'structured'):
            self.provider.requested_recipe_hints = self.repository.recipe_hints
        feedback = []
        enrichment_notes = list(discovery_notes)
        if hasattr(self.provider, 'structured'):
            self.provider.previous_attempt = None
        meals = None
        audit = None
        for attempt in range(2):
            trace.append(f"{'replace' if target else 'generate'}:{attempt+1}")
            try:
                if offline:
                    if target or context.requirements or context.confirmed_images or any(m.background or m.age is not None and m.age < 18 for m in context.members):
                        return TurnResult(reply="离线基础演示不能可靠处理特殊要求、图片或局部换菜；请使用模型模式。原方案保留。", status="rejected")
                    from .pipeline import plan_meals
                    legacy = plan_meals(legacy_profile(context), use_llm=False)
                    meals = split_legacy(context, legacy, self.repository)
                else:
                    selected_pool = pool
                    if not target and hasattr(self.provider, "select_ingredients"):
                        trace.append("select_database_ingredients")
                        selected_pool = self.provider.refine_ingredients(context, pool, evidence, feedback) if hasattr(self.provider, "refine_ingredients") else self.provider.select_ingredients(context, pool, evidence)
                        if not selected_pool:
                            raise ValueError("当前忌口和数据库范围内没有可用于规划的食材，请调整条件或补充数据库。")
                        enrichment_notes.extend(getattr(self.provider, 'ingredient_selection_notes', []))
                    proposal = self.provider.propose(context, selected_pool, evidence, feedback, target=target)
                    if hasattr(self.provider, 'structured'):
                        self.provider.previous_attempt = ([m.model_dump() for m in proposal] if isinstance(proposal,list) else proposal.model_dump())
                    if target:
                        if proposal.id != target.id or proposal.role != target.role:
                            raise ValueError("局部替换必须保留目标菜品ID与角色。")
                        if proposal.model_dump(exclude={"name"}) == target.model_dump(exclude={"name"}):
                            raise ValueError("替换不能只更改菜名，须改变实际食材或做法。")
                        meals = deepcopy(context.current().meals)
                        for meal in meals:
                            meal.dishes = [proposal if d.id == target.id else d for d in meal.dishes]
                    else:
                        meals = proposal
                # Cooking water belongs in preparation, not priced food records.
                for meal in meals:
                    for dish in meal.dishes:
                        for portion in dish.portions:
                            for name in ("水", "清水", "饮用水"):
                                if name in portion.ingredients:
                                    amount = portion.ingredients.pop(name)
                                    portion.preparation += f"；烹调用{name}{amount:g}ml（不作采购食材核算）"
                            normalized = {}
                            for name, amount in portion.ingredients.items():
                                key = self.repository.resolve(name)
                                normalized[key] = normalized.get(key, 0) + amount
                            portion.ingredients = normalized
                if not offline:
                    from .food_enrichment import enrich
                    used = {key for meal in meals for dish in meal.dishes
                            for portion in dish.portions for key in portion.ingredients}
                    actual = {i.id: i for i in self.repository.all() if i.id in used and i.planning_ready}
                    trace.append("supplement_actual_food_data")
                    try:
                        _, evidence, supplement_notes = enrich(self.provider, self.evidence, self.repository, actual, evidence)
                        enrichment_notes.extend(supplement_notes)
                    except (LLMError, ValueError) as exc:
                        enrichment_notes.append("缺项联网/估算暂不可用，保留本地数据及缺失标记：" + str(exc)[:200])
                trace.append("calculate_and_audit")
                audit = audit_plan(context, meals, self.repository, evidence)
                if not offline:
                    from .recipe_discovery import audit_requested_recipes
                    audit.hard_errors.extend(audit_requested_recipes(meals, self.repository.recipe_hints))
                audit.data.extend(dict.fromkeys(enrichment_notes))
                if not offline and hasattr(self.provider, "review"):
                    trace.append("semantic_review")
                    review = self.provider.review(context, meals, evidence)
                    expected = {r.id for r in context.requirements}
                    if len(review.requirements) != len(expected) or {r.requirement_id for r in review.requirements} != expected:
                        raise ValueError("特殊要求语义复核遗漏或引用了不存在的要求。")
                    if review.request.requirement_id != "latest-request":
                        raise ValueError("语义复核没有正确关联本轮请求。")
                    dish_ids = {d.id for m in meals for d in m.dishes}
                    evidence_ids = {e.id for e in evidence}
                    for item in review.requirements+[review.request]:
                        if set(item.dish_ids) - dish_ids or set(item.evidence_ids) - evidence_ids:
                            raise ValueError("语义复核引用了不存在的菜品或证据。")
                        audit.special.append(f"模型语义复核（{item.verdict}，非程序证明）：{item.explanation}")
                        if item.verdict == "conflict":
                            audit.hard_errors.append("语义复核指出明确要求冲突："+item.explanation)
                feedback = audit.hard_errors+[x for x in audit.nutrition if "偏离" in x or "低于" in x]
                if not feedback or offline:
                    break
            except (LLMError, ValueError) as exc:
                feedback = [str(exc)]
                meals = None
        if meals is None or audit is None or not audit.passed:
            trace.append("retain_previous")
            return TurnResult(reply="本次方案未通过校验，原方案保留：\n"+"\n".join("- "+x for x in feedback), status="rejected")
        revision = PlanRevision(parent_id=context.current_revision_id, request=text, target_dish_id=target.id if target else None,
            meals=meals, audit=audit, evidence=evidence,
            context_snapshot={"settings": context.settings.model_dump(), "members": [m.model_dump() for m in context.members],
                              "requirements": [r.model_dump() for r in context.requirements],
                              "food_estimates": [asdict(i) for i in self.repository.overrides.values()]},
            source="离线基础演示" if offline else self.provider.name)
        previous = context.current()
        context.revisions.append(revision)
        context.current_revision_id = revision.id
        context.pending_action = None
        trace.append("commit")
        change = f"已替换“{target.name}”，其余菜品保持不变。" if target else "已生成新的家庭菜单。"
        if audit.total_cost is None:
            change += "成本数据不完整，不能判定预算通过。"
        elif previous and previous.audit.total_cost is not None:
            change += f"采购估算由 {previous.audit.total_cost:.2f} 元变为 {audit.total_cost:.2f} 元。"
        else:
            change += f"采购估算 {audit.total_cost:.2f} 元。"
        change += "菜品、食材和营养汇总见下方。"
        if planner_mode:
            explanation = None
            if not offline and hasattr(self.provider, "explain_plan"):
                try:
                    trace.append("explain_audited_plan")
                    explanation = self.provider.explain_plan(context, revision)
                except LLMError:
                    trace.append("explain_fallback_to_audit")
            change = render_plan(context, revision, explanation)
        return TurnResult(reply=change, status="committed", revision_id=revision.id)

    def handle_turn(self, token, text, images=None, request_id=None, *, command=None, settings_patch=None, image_confirmation=None, assistant=False, planner_mode=False, offline_plan=False, explicit_settings_patch=None, planning_members=None, selected_member_ids=None):
        images = images or []
        if not text.strip() and not images:
            return TurnResult(reply="请输入消息或上传图片。", status="error")
        if len(text) > 12000:
            return TurnResult(reply="单条消息最多12000字。", status="error")
        request_id = request_id or uid()
        started = time.monotonic()
        lease, previous = self.store.begin(token, request_id)
        if previous:
            return previous
        context = self.store.load(token)
        self.repository.use_snapshot(context.current())
        original = context.model_copy(deep=True)
        message = Message(role="user", content=text or "请识别图片", attachments=["图片（原始文件不长期保存）"]*len(images))
        history = context.assistant_messages if assistant else context.messages
        history.append(message)
        trace = ["receive", "understand"]
        usage_before = dict(getattr(self.provider, "usage", {}))
        try:
            if planning_members is not None and not assistant:
                remaining = {m.id for m in planning_members}
                context.members = planning_members
                context.selected_member_ids = selected_member_ids
                context.settings.people = len(planning_members)
                context.requirements = [r for r in context.requirements if not r.member_ids or set(r.member_ids) <= remaining]
                context.pending_questions = []
                context.pending_action = None
            if images:
                if assistant:
                    raise ValueError("图片请通过主规划对话上传。")
                if text.strip():
                    caption_decision = self.provider.interpret(context, text)
                    self._apply(context, caption_decision, message)
                candidates, question = self.provider.recognize(images, self.repository.all(), text)
                context.image_candidates = candidates
                if not candidates:
                    question = "未识别到可靠候选，请用文字描述食材并说明数量。"
                result = TurnResult(reply=question+"\n图片不能确定隐藏配料、过敏原或实际重量。", status="clarify")
            else:
                if planner_mode and not command and hasattr(self.provider, "coordinate"):
                    decision = self.provider.coordinate(context, text, settings_patch or {})
                elif command:
                    decision = Decision(intent=command, settings_patch=settings_patch or {}, confirmed_images=image_confirmation or [])
                else:
                    interpretation_context = context
                    if assistant:
                        interpretation_context = context.model_copy(deep=True)
                        interpretation_context.messages = context.messages[-6:]+context.assistant_messages[-10:]
                    decision = self.provider.interpret(interpretation_context, text)
                if assistant:
                    # All side-assistant requests are read-only answers, including
                    # imperative general tasks such as writing code or prose.
                    decision = Decision(intent="question", needs_web=decision.needs_web)
                if planner_mode:
                    decision = prepare_planner(context, decision, text, settings_patch, explicit_settings_patch)
                if not assistant and not (command == "update" and text == "离线基础演示"):
                    self._apply(context, decision, message)
                if planner_mode:
                    apply_defaults(context, decision)
                if command == "image":
                    context.image_candidates = []
                trace.append("update_context")
                if offline_plan:
                    result = self._plan(context, text, Decision(intent="plan"), trace, offline=True, planner_mode=planner_mode)
                elif decision.intent == "undo":
                    current = context.current()
                    parent = next((r for r in context.revisions if current and r.id == current.parent_id), None)
                    if not parent:
                        result = TurnResult(reply="没有可撤销到的上一版本。")
                    else:
                        audit = audit_plan(context, parent.meals, self.repository, parent.evidence)
                        if not audit.passed:
                            result = TurnResult(reply="上一版本不满足当前要求，暂不恢复："+"；".join(audit.hard_errors), status="rejected")
                        else:
                            context.current_revision_id = parent.id
                            result = TurnResult(reply=render_plan(context, parent) if planner_mode else "已恢复上一菜单版本，当前需求仍保留。", revision_id=parent.id, status="committed")
                elif decision.intent == "question":
                    query, health = self._query(context, text, question=True)
                    evidence = self.evidence.retrieve(query, explicit_web=decision.needs_web, health=health)
                    trace.extend(["retrieve", "read_only_tools"])
                    answer_context = context
                    if assistant:
                        answer_context = context.model_copy(deep=True)
                        answer_context.messages = context.messages[-6:]+context.assistant_messages[-10:]
                    answer = getattr(self.provider, "answer_assistant", self.provider.answer) if assistant else self.provider.answer
                    reply = answer(answer_context, text, evidence, lambda name, args: self.dispatch(context, name, args))
                    result = TurnResult(reply=reply)
                elif decision.intent in ("plan", "replace"):
                    result = self._plan(context, text, decision, trace, planner_mode=planner_mode)
                elif command == "update" and text == "离线基础演示":
                    result = self._plan(context, text, Decision(intent="plan"), trace, offline=True)
                elif context.pending_questions:
                    result = self._conversation_reply(context, decision)
                elif decision.intent in ("update", "clarify") and not context.current() and any(
                        m.role == "user" and any(t in m.content for t in ("规划", "安排菜单", "生成菜单")) for m in context.messages):
                    result = self._plan(context, text, Decision(intent="plan", needs_web=decision.needs_web), trace, planner_mode=planner_mode)
                else:
                    result = self._conversation_reply(context, decision)
            if planner_mode and result.status == "rejected":
                result.status = "clarify"
                result.reply += "\n请调整上述冲突条件，或告诉我优先保留哪些条件，我会重新规划；当前旧方案保留。"
            elif planner_mode and result.status == "answered":
                result.status = "clarify"
                result.reply += "\n接下来想按当前条件生成新菜单，还是继续调整需求？"
            context.trace = trace
            result.trace = trace
            result.elapsed_seconds = round(time.monotonic()-started, 3)
            result.usage = {k: v-usage_before.get(k, 0) for k, v in getattr(self.provider, "usage", {}).items()}
            history = context.assistant_messages if assistant else context.messages
            history.append(Message(role="assistant", content=result.reply, revision_id=result.revision_id))
            self.store.finish(token, request_id, lease, context, result)
            return result
        except (LLMError, ValueError) as exc:
            # Parsing/update failure is transactional: no partial context patch,
            # current menu and all earlier messages remain intact.
            original_history = original.assistant_messages if assistant else original.messages
            original_history.append(message)
            result = TurnResult(reply=str(exc), status="clarify" if planner_mode and isinstance(exc, ValueError) else "error", trace=trace, elapsed_seconds=round(time.monotonic()-started, 3))
            original_history.append(Message(role="assistant", content=result.reply))
            self.store.finish(token, request_id, lease, original, result)
            return result
        except Exception:
            self.store.release(token, lease)
            raise
