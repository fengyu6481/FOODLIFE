import base64
from copy import deepcopy
from io import BytesIO
import json
import math
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from PIL import Image

from food_agent.chat_provider import image_content
from food_agent.conversation import ConversationService
from food_agent.domain import Decision, Dish, Meal, Member, MemberUpdate, PlanningContext, Portion, Requirement, Settings
from food_agent.knowledge import EvidenceProvider, IngredientRepository, safe_url
from food_agent.llm import LLMError
from food_agent.plan_tools import audit_plan
from food_agent.storage import SessionBusy, Store


def fixture(context):
    result = []
    for day in range(1, context.settings.days+1):
        for slot in ("早餐", "午餐", "晚餐"):
            dishes = []
            for role, name, ingredient, amount in (("主食", "蒸米饭", "大米", 90), ("主菜", "清煮鸡胸肉", "鸡胸肉", 120), ("配菜", "清煮菠菜", "菠菜", 150)):
                dishes.append(Dish(name=name, role=role, prep_minutes=25, serving_temperature="warm", steps=[f"将{ingredient}充分加热熟透，温热食用。"],
                    portions=[Portion(member_id=m.id, ingredients={ingredient: amount if n == 0 else amount*.6}) for n, m in enumerate(context.members)]))
            result.append(Meal(day=day, meal_type=slot, dishes=dishes))
    return result


class FakeProvider:
    name = "Scripted test provider (not a language model)"
    def __init__(self):
        self.decision = Decision(intent="plan")
        self.proposals = 0
        self.fail = False
        self.expensive = False
        self.forbidden = False
        self.answer_calls = 0
        self.last_evidence = None
        self.selected_ingredients = None
        self.usage = {"calls": 0}

    def interpret(self, context, text):
        self.usage["calls"] += 1
        return self.decision.model_copy(deep=True)

    def propose(self, context, ingredients, evidence, feedback, target=None):
        self.proposals += 1
        self.selected_ingredients = set(ingredients)
        self.last_evidence = evidence
        if self.fail:
            raise LLMError("模拟超时")
        if target:
            dish = target.model_copy(deep=True)
            dish.name = "清煮豆腐"
            dish.steps = ["将豆腐充分煮熟后温热食用。"]
            dish.portions = [Portion(member_id=m.id, ingredients={"豆腐": 180}) for m in context.members]
            if self.expensive:
                dish.portions = [Portion(member_id=m.id, ingredients={"三文鱼": 1000}) for m in context.members]
                dish.name, dish.steps = "清煮三文鱼", ["将三文鱼煮熟。"]
            if self.forbidden:
                dish.portions[0].ingredients = {"花生": 100}
            return dish
        return fixture(context)

    def select_ingredients(self, context, ingredients, evidence):
        return ingredients

    def recognize(self, images, ingredients, text):
        for data in images:
            image_content(data)
        return [{"label": "菠菜", "ingredient_ids": ["菠菜"], "uncertainties": ["重量未知"]}], "请确认菠菜及数量。"

    def answer(self, context, text, evidence, dispatch):
        self.answer_calls += 1
        return json.dumps(dispatch("meal_nutrition", {"day": 1, "meal_type": "早餐"}), ensure_ascii=False)


class ConversationCases(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = Store(Path(self.temp.name)/"db.sqlite3")
        self.provider = FakeProvider()
        self.evidence = EvidenceProvider(self.store)
        self.service = ConversationService(self.store, self.provider, self.evidence)
        self.token = Store.new_token()

    def run_turn(self, text="生成菜单", **kwargs):
        return self.service.handle_turn(self.token, text, **kwargs)

    def plan(self):
        self.provider.decision = Decision(intent="plan")
        result = self.run_turn()
        self.assertEqual(result.status, "committed", result.reply)
        return self.store.load(self.token).current()

    def replace(self, dish):
        self.provider.decision = Decision(intent="replace", target_dish_id=dish.id)
        return self.run_turn("只替换这道菜")

    def test_01_generate_full_three_meals(self):
        revision = self.plan()
        self.assertEqual(len(revision.meals), 3)
        self.assertEqual(sum(len(m.dishes) for m in revision.meals), 9)

    def test_supplements_cover_actual_proposal_not_only_selection(self):
        self.provider.select_ingredients = lambda context, pool, evidence: {'大米': pool['大米']}
        seen = []
        def supplement(provider, evidence_provider, repository, selected, evidence):
            seen.append(set(selected))
            return selected, evidence, []
        with patch('food_agent.food_enrichment.enrich', side_effect=supplement):
            self.plan()
        self.assertTrue(seen)
        self.assertEqual(seen[0], {'大米', '鸡胸肉', '菠菜'})

    def test_replacement_supplements_only_actual_foods(self):
        old = self.plan()
        seen = []
        def supplement(provider, evidence_provider, repository, selected, evidence):
            seen.append(set(selected))
            return selected, evidence, []
        with patch('food_agent.food_enrichment.enrich', side_effect=supplement):
            result = self.replace(old.meals[0].dishes[1])
        self.assertEqual(result.status, 'committed', result.reply)
        self.assertEqual(seen[0], {'大米', '鸡胸肉', '菠菜', '豆腐'})

    def test_raw_millet_can_be_cooked_into_named_porridge(self):
        from dataclasses import replace
        records = self.service.repository.all()
        millet = next(i for i in records if i.id == '小米')
        porridge = replace(millet, id='小米粥')
        self.service.repository.all = lambda: records + [porridge]
        context = self.store.load(self.token)
        meals = fixture(context)
        dish = meals[0].dishes[0]
        dish.name = '小米粥'
        dish.steps = ['将小米加水煮成小米粥。']
        for portion in dish.portions:
            portion.ingredients = {'小米': 50}
        audit = audit_plan(context, meals, self.service.repository)
        self.assertFalse(any('未计量食材：小米粥' in e for e in audit.hard_errors))

    def test_02_member_portions_are_summed(self):
        revision = self.plan()
        rice = next(r for r in revision.audit.shopping if r["食材"] == "大米")
        self.assertAlmostEqual(rice["数量"], .432)
        self.assertAlmostEqual(revision.audit.member_daily["member-2"]["1"][0], revision.audit.member_daily["member-1"]["1"][0]*.6, places=2)

    def test_03_replace_only_one_dish(self):
        old = self.plan()
        target = old.meals[1].dishes[1]
        result = self.replace(target)
        self.assertEqual(result.status, "committed", result.reply)
        new = self.store.load(self.token).current()
        before = {d.id: d.model_dump() for m in old.meals for d in m.dishes if d.id != target.id}
        after = {d.id: d.model_dump() for m in new.meals for d in m.dishes if d.id != target.id}
        self.assertEqual(before, after)
        self.assertEqual(new.parent_id, old.id)

    def test_04_ambiguous_name_asks(self):
        old = self.plan()
        self.provider.decision = Decision(intent="replace", target_name="清煮鸡胸肉")
        result = self.run_turn("替换清煮鸡胸肉")
        self.assertEqual(result.status, "clarify")
        self.assertEqual(self.store.load(self.token).current().id, old.id)

    def test_05_disambiguation_keeps_pending_target(self):
        self.plan()
        self.provider.decision = Decision(intent="replace", target_name="清煮鸡胸肉")
        self.run_turn("替换清煮鸡胸肉")
        self.assertEqual(self.store.load(self.token).pending_action["target_name"], "清煮鸡胸肉")
        self.provider.decision = Decision(intent="replace", target_name="清煮鸡胸肉", target_day=1, target_meal="午餐")
        self.assertEqual(self.run_turn("第一天午餐").status, "committed")

    def test_06_budget_failure_keeps_old_plan(self):
        old = self.plan()
        self.provider.expensive = True
        result = self.replace(old.meals[0].dishes[1])
        self.assertEqual(result.status, "rejected")
        self.assertEqual(self.store.load(self.token).current().id, old.id)

    def test_07_unknown_food_rejected(self):
        old = self.plan()
        self.provider.forbidden = True
        self.assertEqual(self.replace(old.meals[0].dishes[1]).status, "rejected")

    def test_08_model_failure_keeps_old(self):
        old = self.plan()
        self.provider.fail = True
        self.assertEqual(self.replace(old.meals[0].dishes[1]).status, "rejected")
        self.assertEqual(self.store.load(self.token).current().id, old.id)

    def test_09_duplicate_request_id_calls_model_once(self):
        first = self.run_turn(request_id="same")
        second = self.run_turn(request_id="same")
        self.assertEqual(first.revision_id, second.revision_id)
        self.assertEqual(self.provider.proposals, 1)

    def test_10_two_sessions_isolated(self):
        self.plan()
        self.assertFalse(self.store.load(Store.new_token()).messages)

    def test_11_new_store_restores_session(self):
        revision = self.plan()
        self.assertEqual(Store(self.store.path).load(self.token).current().id, revision.id)

    def test_12_expired_session_is_purged(self):
        self.plan()
        with self.store.connect() as db:
            db.execute("UPDATE sessions SET expires=0")
        self.assertFalse(self.store.load(self.token).messages)
        with self.store.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM turns").fetchone()[0], 0)

    def test_13_clear_history(self):
        self.plan()
        self.store.clear(self.token)
        self.assertFalse(self.store.load(self.token).messages)

    def test_14_active_lease_blocks_other_turn(self):
        lease, _ = self.store.begin(self.token, "busy")
        with self.assertRaises(SessionBusy):
            self.run_turn()
        self.store.release(self.token, lease)

    def test_15_invalid_token_rejected(self):
        with self.assertRaises(ValueError):
            self.store.load("../../other")

    def test_16_question_never_replans(self):
        old = self.plan()
        calls = self.provider.proposals
        self.provider.decision = Decision(intent="question")
        answer = self.run_turn("第一天早餐热量是多少")
        self.assertIn("kcal", answer.reply)
        self.assertEqual(self.provider.proposals, calls)
        self.assertEqual(self.store.load(self.token).current().id, old.id)

    def test_17_read_only_tool_disallows_writes(self):
        with self.assertRaises(ValueError):
            self.service.dispatch(self.store.load(self.token), "execute_sql", {})

    def test_18_assistant_history_is_separate(self):
        self.plan()
        self.provider.decision = Decision(intent="question")
        self.run_turn("早餐热量", assistant=True)
        context = self.store.load(self.token)
        self.assertEqual(len(context.messages), 2)
        self.assertEqual(len(context.assistant_messages), 2)

    def test_19_assistant_wont_modify(self):
        old = self.plan()
        self.provider.decision = Decision(intent="replace", target_name="清煮鸡胸肉")
        self.run_turn("换鸡肉", assistant=True)
        self.assertEqual(self.store.load(self.token).current().id, old.id)

    def test_assistant_general_tasks_ignore_planner_updates(self):
        old = self.plan()
        before = self.store.load(self.token)
        calls = self.provider.proposals
        self.provider.decision = Decision(intent="plan", settings_patch={"days": 7},
            member_updates=[MemberUpdate(id="member-1", background=["不应写入"])],
            requirements=[Requirement(original="不应写入", interpretation="误识别")])
        for text in ("写一个冒泡排序", "今天如何"):
            result = self.run_turn(text, assistant=True)
            self.assertNotEqual(result.status, "error")
        after = self.store.load(self.token)
        self.assertEqual(self.provider.answer_calls, 2)
        self.assertEqual(self.provider.proposals, calls)
        self.assertEqual(after.current().id, old.id)
        self.assertEqual(after.settings, before.settings)
        self.assertEqual(after.members, before.members)
        self.assertEqual(after.requirements, before.requirements)
        self.assertEqual(after.messages, before.messages)
        self.assertEqual(len(after.assistant_messages), 4)

    def test_20_diabetes_background_preserved_without_target(self):
        self.provider.decision = Decision(intent="update", member_updates=[MemberUpdate(id="member-1", background=["糖尿病"])], requirements=[Requirement(original="其中一人糖尿病", interpretation="成员1的健康背景", rule="background")], questions=["有医生给出的饮食要求吗？"])
        self.assertEqual(self.run_turn("其中一人糖尿病").status, "answered")
        context = self.store.load(self.token)
        self.assertIsNone(context.members[0].calorie_target)
        self.assertEqual(context.members[0].background, ["糖尿病"])

    def test_21_generate_button_cannot_skip_questions(self):
        self.provider.decision = Decision(intent="update", member_updates=[MemberUpdate(id="member-2", background=["小孩"])], questions=["孩子几岁？"])
        self.run_turn("有小孩")
        self.assertEqual(self.run_turn("生成", command="plan").status, "clarify")

    def test_22_child_age_is_required(self):
        self.provider.decision = Decision(intent="plan", member_updates=[MemberUpdate(id="member-2", background=["小孩"])])
        self.assertEqual(self.run_turn("有小孩").status, "clarify")
        self.assertIn("年龄", self.store.load(self.token).pending_questions[0])

    def test_23_child_does_not_inherit_adult_target(self):
        context = PlanningContext()
        context.settings.calorie_target = 2000
        context.members[1].age = 7
        audit = audit_plan(context, fixture(context), self.service.repository)
        self.assertTrue(any("成员2未提供个人热量目标" in warning for warning in audit.nutrition))

    def test_24_unmapped_requirement_preserved(self):
        self.provider.decision = Decision(intent="update")
        self.run_turn("这几天尽量做适合带到学校的饭")
        self.assertIn("带到学校", self.store.load(self.token).requirements[0].original)

    def test_25_warm_rule_rejects_cold_dish(self):
        context = PlanningContext(requirements=[Requirement(original="温热食用", interpretation="不吃冷食", rule="warm", check="programmatic")])
        meals = fixture(context)
        meals[0].dishes[0].serving_temperature = "cold"
        self.assertFalse(audit_plan(context, meals, self.service.repository).passed)

    def test_26_member_allergy_applies_to_shared_food(self):
        context = PlanningContext()
        context.members[1].allergies = ["鸡肉"]
        self.assertFalse(audit_plan(context, fixture(context), self.service.repository).passed)

    def test_27_missing_member_portion_rejected(self):
        context = PlanningContext()
        meals = fixture(context)
        meals[0].dishes[0].portions.pop()
        self.assertFalse(audit_plan(context, meals, self.service.repository).passed)

    def test_28_missing_meal_rejected(self):
        context = PlanningContext()
        self.assertFalse(audit_plan(context, fixture(context)[:2], self.service.repository).passed)

    def test_29_unknown_citation_rejected(self):
        context = PlanningContext()
        meals = fixture(context)
        meals[0].dishes[0].evidence_ids = ["fabricated"]
        self.assertFalse(audit_plan(context, meals, self.service.repository).passed)

    def test_replacement_retains_saved_evidence_when_retrieval_changes(self):
        original_propose = self.provider.propose
        def cited_proposal(context, ingredients, evidence, feedback, target=None):
            proposal = original_propose(context, ingredients, evidence, feedback, target)
            dishes = [proposal] if target else [d for m in proposal for d in m.dishes]
            for dish in dishes:
                dish.evidence_ids = [evidence[0].id]
            return proposal
        self.provider.propose = cited_proposal
        old = self.plan()
        saved = old.evidence[0]
        fresh = saved.model_copy(update={'id': 'fresh-retrieval', 'passage': 'New retrieval result'})
        with patch.object(self.evidence, 'retrieve', return_value=[fresh]):
            result = self.replace(old.meals[0].dishes[1])
        self.assertEqual(result.status, 'committed', result.reply)
        current = self.store.load(self.token).current()
        self.assertEqual({e.id for e in current.evidence}, {e.id for e in old.evidence} | {fresh.id})
        self.assertEqual(next(e for e in current.evidence if e.id == saved.id), saved)
        for before, after in zip(old.meals, current.meals):
            for original, updated in zip(before.dishes, after.dishes):
                if original.id != old.meals[0].dishes[1].id:
                    self.assertEqual(original, updated)
        # A second replacement must retain the same provenance across revisions.
        with patch.object(self.evidence, 'retrieve', return_value=[]):
            result = self.replace(current.meals[1].dishes[1])
        self.assertEqual(result.status, 'committed', result.reply)

    def test_replacement_still_rejects_fabricated_evidence(self):
        old = self.plan()
        original_propose = self.provider.propose
        def fabricated_proposal(*args, **kwargs):
            dish = original_propose(*args, **kwargs)
            dish.evidence_ids = ['fabricated-not-in-any-revision']
            return dish
        self.provider.propose = fabricated_proposal
        result = self.replace(old.meals[0].dishes[1])
        self.assertEqual(result.status, 'rejected', result.reply)
        self.assertIn('不存在的证据', result.reply)
        self.assertEqual(self.store.load(self.token).current().id, old.id)

    def test_30_evidence_is_supplied_before_generation(self):
        self.plan()
        self.assertTrue(self.provider.last_evidence)
        self.assertTrue(self.provider.last_evidence[0].url.startswith("https://www.nhc.gov.cn"))

    def test_31_image_actual_bytes_and_confirmation(self):
        buf = BytesIO()
        Image.new("RGB", (20, 20), "green").save(buf, format="PNG")
        self.provider.decision = Decision(intent="image")
        self.assertEqual(self.run_turn("这是什么", images=[buf.getvalue()]).status, "clarify")
        self.assertTrue(self.store.load(self.token).image_candidates)
        self.assertEqual(self.run_turn("生成", command="plan").status, "clarify")
        self.run_turn("确认", command="update", image_confirmation=[{"ingredient_id": "菠菜", "quantity": 200, "unit": "g"}])
        self.assertFalse(self.store.load(self.token).image_candidates)

    def test_32_invalid_image_rejected(self):
        with self.assertRaises(ValueError):
            image_content(b"not an image")

    def test_33_image_limit(self):
        with self.assertRaises(ValueError):
            image_content(b"x"*(2*1024*1024+1))

    def test_34_exif_is_removed(self):
        image = Image.new("RGB", (10, 10))
        exif = Image.Exif()
        exif[270] = "private description"
        buf = BytesIO()
        image.save(buf, format="JPEG", exif=exif)
        encoded = image_content(buf.getvalue())["image_url"]["url"].split(",", 1)[1]
        with Image.open(BytesIO(base64.b64decode(encoded))) as sanitized:
            self.assertFalse(sanitized.getexif())

    def test_35_image_missing_quantity_rejected(self):
        result = self.run_turn("确认", command="update", image_confirmation=[{"ingredient_id": "菠菜", "unit": "g"}])
        self.assertEqual(result.status, "error")

    def test_36_undo_preserves_versions(self):
        old = self.plan()
        self.replace(old.meals[0].dishes[1])
        result = self.run_turn("撤销", command="undo")
        self.assertEqual(result.revision_id, old.id)
        self.assertEqual(len(self.store.load(self.token).revisions), 2)

    def test_37_invalid_patch_is_atomic(self):
        old = self.plan()
        self.run_turn("错误参数", command="update", settings_patch={"budget": -1})
        context = self.store.load(self.token)
        self.assertEqual(context.settings.budget, 120)
        self.assertEqual(context.current().id, old.id)

    def test_38_question_cannot_smuggle_parameter_change(self):
        self.provider.decision = Decision(intent="question", settings_patch={"budget": 1000})
        self.assertEqual(self.run_turn("预算多少").status, "error")
        self.assertEqual(self.store.load(self.token).settings.budget, 120)

    def test_39_private_fetch_urls_rejected(self):
        for value in ("http://localhost/x", "http://127.0.0.1", "http://169.254.169.254", "file:///etc/passwd", "https://user:password@example.com"):
            self.assertFalse(safe_url(value))

    def test_40_settings_change_keeps_menu_history(self):
        old = self.plan()
        self.run_turn("预算改为80", command="update", settings_patch={"budget": 80})
        context = self.store.load(self.token)
        self.assertEqual(context.settings.budget, 80)
        self.assertEqual(context.current().id, old.id)

    def test_41_nonfinite_amount_rejected(self):
        context = PlanningContext()
        meals = fixture(context)
        meals[0].dishes[0].portions[0].ingredients["大米"] = math.nan
        self.assertFalse(audit_plan(context, meals, self.service.repository).passed)

    def test_42_no_false_medical_pass(self):
        context = PlanningContext(requirements=[Requirement(original="糖尿病", interpretation="背景", rule="background")])
        audit = audit_plan(context, fixture(context), self.service.repository)
        self.assertTrue(audit.special)
        self.assertIn("不代表医学安全", audit.special[0])

    def test_43_refine_same_requirement_does_not_duplicate(self):
        self.provider.decision = Decision(intent="update", requirements=[Requirement(id="diabetes", original="成员1糖尿病", interpretation="背景", rule="background")])
        self.run_turn()
        self.provider.decision.requirements[0].interpretation = "已确认没有医嘱指标"
        self.run_turn("没有医嘱")
        requirements = self.store.load(self.token).requirements
        self.assertEqual(len(requirements), 1)
        self.assertIn("没有医嘱", requirements[0].interpretation)

    def test_44_new_member_can_be_updated_in_same_turn(self):
        self.provider.decision = Decision(intent="update", settings_patch={"people": 3}, member_updates=[MemberUpdate(id="member-3", age=8, background=["儿童"])])
        self.assertEqual(self.run_turn("第三个人是8岁小孩").status, "answered")
        self.assertEqual(self.store.load(self.token).members[2].age, 8)

    def test_45_ambiguous_cold_requirement_cannot_silently_confirm(self):
        self.provider.decision = Decision(intent="plan", requirements=[Requirement(original="这几天不能吃凉的", interpretation="只吃温热", rule="warm", check="programmatic")])
        self.assertEqual(self.run_turn("这几天不能吃凉的").status, "clarify")
        self.assertIsNone(self.store.load(self.token).current())

    def test_46_search_failure_keeps_local_evidence(self):
        class BrokenSearch:
            def search(self, *args, **kwargs):
                raise TimeoutError()
        evidence = EvidenceProvider(self.store, BrokenSearch())
        results = evidence.retrieve("家庭 膳食", explicit_web=True)
        self.assertTrue(results)
        self.assertTrue(any("失败" in n for n in evidence.notices))

    def test_47_empty_search_does_not_invent_source(self):
        class EmptySearch:
            def search(self, *args, **kwargs):
                return []
        evidence = EvidenceProvider(self.store, EmptySearch())
        results = evidence.retrieve("儿童", explicit_web=True, health=True)
        self.assertFalse(any(e.kind == "web" for e in results))
        self.assertTrue(any("未获得" in n for n in evidence.notices))

    def test_48_failed_fetch_summary_is_not_full_text(self):
        class SummarySearch:
            def search(self, *args, **kwargs):
                return [{"url": "https://www.nhc.gov.cn/example", "title": "指南", "summary": "仅搜索摘要"}]
            def fetch(self, *args, **kwargs):
                raise TimeoutError()
        evidence = EvidenceProvider(self.store, SummarySearch())
        results = evidence.retrieve("儿童", explicit_web=True, health=True)
        web = [e for e in results if e.kind == "web"]
        self.assertEqual(len(web), 1)
        self.assertFalse(web[0].full_text)

    def test_49_main_ui_offline_plan_survives_rerun(self):
        from streamlit.testing.v1 import AppTest
        with patch.dict(os.environ, {"FOOD_AGENT_PERSISTENCE": "disabled", "FOOD_AGENT_LEGACY_UI": "0"}):
            app = AppTest.from_file(str(Path(__file__).resolve().parent.parent/"app.py"), default_timeout=30).run()
            next(b for b in app.button if b.label == "离线基础演示").click().run(timeout=30)
            self.assertFalse(app.exception)
            self.assertTrue(any("采购估算总计" in m.value for m in app.markdown))
            app.run()
            self.assertFalse(app.exception)
            service = app.session_state["volatile_service"]
            context = service.store.load(app.session_state["volatile_token"])
            self.assertEqual(len(context.revisions), 1)
            self.assertEqual(len(context.messages), 2)

    def test_50_semantic_conflict_prevents_commit(self):
        from food_agent.domain import SemanticReview, RequirementReview
        self.provider.decision = Decision(intent="plan", requirements=[Requirement(id="soft", original="要容易咀嚼", interpretation="切小并煮软")])
        self.provider.review = lambda *args: SemanticReview(request=RequirementReview(requirement_id="latest-request", verdict="considered", explanation="已生成"), requirements=[RequirementReview(requirement_id="soft", verdict="conflict", explanation="做法明确要求保持坚硬，与煮软要求相反")])
        self.assertEqual(self.run_turn().status, "rejected")
        self.assertIsNone(self.store.load(self.token).current())

    def test_51_semantic_review_is_not_medical_certification(self):
        from food_agent.domain import SemanticReview, RequirementReview
        self.provider.decision = Decision(intent="plan", requirements=[Requirement(id="medical", original="糖尿病背景，无医嘱指标", interpretation="一般草案", rule="background")])
        self.provider.review = lambda *args: SemanticReview(request=RequirementReview(requirement_id="latest-request", verdict="considered", explanation="已生成"), requirements=[RequirementReview(requirement_id="medical", verdict="uncertain", explanation="一般膳食草案仍需专业核验")])
        self.assertEqual(self.run_turn().status, "committed")
        self.assertTrue(any("非程序证明" in s for s in self.store.load(self.token).current().audit.special))

    def test_52_review_cannot_cite_invented_dish(self):
        from food_agent.domain import SemanticReview, RequirementReview
        self.provider.decision = Decision(intent="plan", requirements=[Requirement(id="soft", original="煮软", interpretation="易咀嚼")])
        self.provider.review = lambda *args: SemanticReview(request=RequirementReview(requirement_id="latest-request", verdict="considered", explanation="已生成"), requirements=[RequirementReview(requirement_id="soft", verdict="considered", explanation="符合", dish_ids=["does-not-exist"])])
        self.assertEqual(self.run_turn().status, "rejected")

    def test_53_invalid_interpretation_reference_gets_one_repair(self):
        from food_agent.chat_provider import DeepSeekChatProvider
        provider = DeepSeekChatProvider(api_key="")
        with patch.object(provider, "structured", side_effect=[Decision(intent="update", resolve_requirement_ids=["invented"]), Decision(intent="update", settings_patch={"budget": 80})]) as structured:
            result = provider.interpret(PlanningContext(), "预算改80元")
        self.assertEqual(result.settings_patch["budget"], 80)
        self.assertEqual(structured.call_count, 2)

    def test_54_vision_provider_transmits_image_content(self):
        from food_agent.chat_provider import DeepSeekChatProvider
        from types import SimpleNamespace
        from unittest.mock import Mock
        client = Mock()
        client.chat.completions.create.return_value = SimpleNamespace(usage=None, choices=[SimpleNamespace(finish_reason="stop", message=SimpleNamespace(content='{"candidates":[{"label":"牛奶"}],"question":"请核对"}'))])
        provider = DeepSeekChatProvider(vision_client=client)
        data = BytesIO()
        Image.new("RGB", (20, 20), "white").save(data, format="PNG")
        candidates, _ = provider.recognize([data.getvalue()], self.service.repository.all())
        request = client.chat.completions.create.call_args.kwargs
        blocks = request["messages"][1]["content"]
        self.assertTrue(blocks[1]["image_url"]["url"].startswith("data:image/jpeg;base64,"))
        self.assertEqual(candidates[0]["label"], "牛奶")

    def test_55_name_cannot_hide_unmetered_garlic(self):
        context = PlanningContext()
        meals = fixture(context)
        meals[0].dishes[2].name = "蒜香菠菜"
        self.assertFalse(audit_plan(context, meals, self.service.repository).passed)

    def test_56_negative_cold_instruction_is_not_a_conflict(self):
        context = PlanningContext(requirements=[Requirement(original="温热食用", interpretation="不要凉拌", rule="warm", check="programmatic")])
        meals = fixture(context)
        meals[0].dishes[0].steps.append("温热上桌，不凉拌、冰镇。")
        self.assertTrue(audit_plan(context, meals, self.service.repository).passed)

    def test_57_offline_does_not_assign_adult_portions_to_child(self):
        self.provider.decision = Decision(intent="update", member_updates=[MemberUpdate(id="member-2", age=8)])
        self.run_turn("成员2年龄8岁")
        result = self.run_turn("离线基础演示", command="update")
        self.assertEqual(result.status, "rejected")
        self.assertIsNone(self.store.load(self.token).current())

    def test_58_low_cholesterol_answer_does_not_require_prescription(self):
        self.provider.decision = Decision(intent="clarify", member_updates=[MemberUpdate(id="member-2", background=["小孩"])],
            requirements=[Requirement(id="chol", original="成人胆固醇高", interpretation="是否有医嘱", rule="background", status="needs_clarification")],
            questions=["小孩几岁？", "是否有医生或营养师给出的医嘱？"])
        self.assertEqual(self.run_turn("我们两个人一个是胆固醇高的成年人一个是小孩，请进行规划").status, "clarify")
        self.provider.decision = Decision(intent="clarify", member_updates=[MemberUpdate(id="member-2", age=10)],
            requirements=[Requirement(original="胆固醇含量要低", interpretation="日常清淡搭配", rule="other")],
            questions_resolved=True, questions=["是否有医生给出的医嘱？"])
        result = self.run_turn("10岁，小孩不能吃辣，胆固醇含量要低")
        self.assertEqual(result.status, "committed", result.reply)
        context = self.store.load(self.token)
        self.assertFalse(context.pending_questions)
        self.assertTrue(any("胆固醇" in r.original for r in context.requirements))
        self.assertIsNone(context.members[0].calorie_target)

    def test_59_explicit_prescription_can_still_require_details(self):
        self.provider.decision = Decision(intent="clarify", questions=["医生规定的指标具体是多少？"])
        self.assertEqual(self.run_turn("请严格按医嘱进行规划").status, "clarify")

    def test_61_intermediate_reply_uses_model_understanding(self):
        self.provider.decision = Decision(intent="update", reply="明白，晚餐偏清淡些，我会保留之前的忌口。",
            requirements=[Requirement(original="晚餐清淡些", interpretation="晚餐少油")])
        result = self.run_turn("晚餐清淡些")
        self.assertEqual(result.reply, self.provider.decision.reply)
        self.assertEqual(self.provider.proposals, 0)

    def test_62_clarification_preserves_reply_and_authoritative_question(self):
        self.provider.decision = Decision(intent="clarify", reply="可以按大人和孩子分别安排份量。", questions=["孩子几岁？"])
        result = self.run_turn("有个小孩")
        self.assertIn(self.provider.decision.reply, result.reply)
        self.assertIn("孩子几岁？", result.reply)
        self.assertEqual(result.status, "clarify")

    def test_63_stale_medical_reply_cannot_reintroduce_prerequisite(self):
        self.provider.decision = Decision(intent="update", reply="请提供医嘱后才能继续。",
            requirements=[Requirement(original="胆固醇低一些", interpretation="清淡少油")])
        result = self.run_turn("胆固醇低一些，先记下")
        self.assertNotIn("医嘱", result.reply)
        self.assertFalse(self.store.load(self.token).pending_questions)

    def test_60_default_plan_is_compact_and_details_are_opt_in(self):
        from streamlit.testing.v1 import AppTest
        with patch.dict(os.environ, {"FOOD_AGENT_PERSISTENCE": "disabled", "FOOD_AGENT_LEGACY_UI": "0"}):
            app = AppTest.from_file(str(Path(__file__).resolve().parent.parent/"app.py"), default_timeout=30).run()
            next(b for b in app.button if b.label == "离线基础演示").click().run(timeout=30)
            self.assertFalse(app.exception)
            text = "\n".join(m.value for m in app.markdown)
            self.assertIn("全家本次规划总热量", text)
            self.assertNotIn("证据完整性", text)
            self.assertNotIn("菜品ID", text)
            app.toggle[-1].set_value(True).run()
            self.assertFalse(app.exception)
            self.assertIn("证据完整性", "\n".join(m.value for m in app.markdown))

    def test_64_seafood_sidebar_restriction_filters_fish_and_shellfish(self):
        from food_agent.plan_tools import allowed_pool
        context = PlanningContext(settings=Settings(allergies=["海鲜"]))
        pool = allowed_pool(context, self.service.repository)
        self.assertNotIn("鲈鱼", pool)
        self.assertNotIn("三文鱼", pool)
        self.assertNotIn("虾仁", pool)
        self.assertNotIn("虾皮", pool)

    def test_65_three_day_plan_requires_nine_distinct_meal_slots(self):
        context = PlanningContext(settings=Settings(days=3))
        meals = fixture(context)
        self.assertEqual(len(meals), 9)
        self.assertTrue(audit_plan(context, meals, self.service.repository).passed)
        self.assertFalse(audit_plan(context, meals[:3], self.service.repository).passed)

    def test_68_plan_applies_saved_sidebar_settings_to_retrieval_and_audit(self):
        result = self.service.handle_turn(self.token, "按当前参数规划三天菜单", command="plan",
            settings_patch={"days": 3, "allergies": ["海鲜"], "budget": 300})
        self.assertEqual(result.status, "committed", result.reply)
        context = self.store.load(self.token)
        self.assertEqual(context.settings.days, 3)
        revision = context.current()
        self.assertEqual(len(revision.meals), 9)
        self.assertEqual({meal.day for meal in revision.meals}, {1, 2, 3})
        self.assertNotIn("鲈鱼", self.provider.selected_ingredients)
        self.assertNotIn("三文鱼", self.provider.selected_ingredients)
        self.assertNotIn("虾仁", self.provider.selected_ingredients)

    def test_69_audit_rejects_model_dish_using_sidebar_excluded_seafood(self):
        context = PlanningContext(settings=Settings(allergies=["海鲜"]))
        meals = fixture(context)
        meals[0].dishes[1].portions[0].ingredients = {"鲈鱼": 120}
        self.assertFalse(audit_plan(context, meals, self.service.repository).passed)

    def test_66_full_plan_runs_database_selection_before_menu_generation(self):
        context = PlanningContext()
        result = self.run_turn()
        self.assertEqual(result.status, "committed")
        self.assertIn("retrieve", result.trace)
        self.assertIn("select_database_ingredients", result.trace)
        self.assertTrue(self.provider.selected_ingredients)

    def test_67_generation_submit_is_inside_current_settings_form(self):
        from streamlit.testing.v1 import AppTest
        with patch.dict(os.environ, {"FOOD_AGENT_PERSISTENCE": "disabled", "FOOD_AGENT_LEGACY_UI": "0"}):
            app = AppTest.from_file(str(Path(__file__).resolve().parent.parent/"app.py"), default_timeout=30).run()
            labels = [b.label for b in app.button]
            self.assertIn("按当前参数生成菜单", labels)
            self.assertNotIn("生成 / 重新规划", labels)


if __name__ == "__main__":
    unittest.main()
