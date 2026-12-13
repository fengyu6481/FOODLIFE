"""Conversation migration/isolation, ephemeral assistant and plan-to-log contracts."""
import json
import time
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor

from fastapi.testclient import TestClient
from sqlalchemy import select, delete

from food_agent.domain import Decision, Message, PlanningContext
from web_api.app import ContextStore
from web_api.database import Entry
from web_api.conversations import ensure_conversations
import test_web_planner as fixtures


class ConversationAPITests(unittest.TestCase):
    setUp = fixtures.PlannerAPITests.setUp
    tearDown = fixtures.PlannerAPITests.tearDown
    seed = fixtures.PlannerAPITests.seed
    turn = fixtures.PlannerAPITests.turn

    def job(self, body):
        response = self.client.post('/api/plans', json=body)
        self.assertEqual(response.status_code, 202, response.text)
        jid = response.json()['job_id']
        for _ in range(200):
            job = self.client.get('/api/jobs/'+jid).json()
            if job.get('status') in ('failed', 'completed'):
                break
            time.sleep(.01)
        self.assertEqual(job['status'], 'completed', job)
        return job['result']

    def test_new_conversation_profile_defaults_and_independent_revisions(self):
        first, a = self.turn('第一段菜单', {'people': 2, 'budget': 300})
        cid = a['conversation_id']
        profile = self.client.get('/api/profile').json()
        profile['members'][0]['allergies'] = ['海鲜']
        self.assertEqual(self.client.patch('/api/profile', json=profile).status_code, 200)
        b = self.client.post('/api/conversations').json()
        self.assertNotEqual(b['conversation_id'], cid)
        self.assertEqual(b['messages'], [])
        self.assertEqual(b['revisions'], [])
        self.assertEqual(b['members'][0]['allergies'], [])
        self.assertEqual(b['selected_member_ids'], [])
        self.assertEqual(b['settings']['people'], 1)
        self.assertEqual(b['requirements'], [])
        second, _ = self.turn('第二段菜单', {'people': 1, 'budget': 300})
        self.assertNotEqual(first['revision_id'], second['revision_id'])
        restored = self.client.post('/api/conversations/'+cid+'/activate').json()
        self.assertEqual(restored['current_revision_id'], first['revision_id'])
        self.assertEqual(restored['settings']['people'], 2)
        self.assertEqual(len(restored['messages']), 2)
        self.assertEqual(len(self.client.get('/api/plans/history').json()['all_revisions']), 2)
        self.assertEqual(len(self.client.get('/api/export').json()['conversations']), 2)
        with TestClient(self.app) as reloaded:
            reloaded.cookies.update(self.client.cookies)
            self.assertEqual(reloaded.get('/api/plans/history').json()['conversation_id'], cid)

    def test_legacy_migration_is_atomic_repeatable_and_preserves_plan_links(self):
        result, before = self.turn('已有菜单')
        ctx = PlanningContext.model_validate({k:v for k,v in before.items() if k not in ('conversation_id', 'all_revisions')})
        ctx.assistant_messages = [Message(role='user', content='旧小助手内容')]
        with self.app.state.db.begin() as db:
            db.execute(delete(Entry).where(Entry.owner == self.owner, Entry.kind.in_(['conversation', 'conversation_index'])))
            db.add(Entry(id=self.owner+':context', owner=self.owner, kind='context', data=ctx.model_dump(mode='json')))
        with ThreadPoolExecutor(max_workers=4) as pool:
            ids = list(pool.map(lambda _: ensure_conversations(self.app.state.db, self.owner), range(4)))
        self.assertEqual(len(set(ids)), 1)
        migrated = self.client.get('/api/plans/history').json()
        self.assertEqual(migrated['messages'], before['messages'])
        self.assertEqual(migrated['revisions'], before['revisions'])
        self.assertEqual(migrated['current_revision_id'], result['revision_id'])
        self.assertEqual(migrated['assistant_messages'], [])
        listing = self.client.get('/api/conversations').json()['conversations']
        self.assertEqual(len(listing), 1)
        self.assertEqual(listing[0]['title'], '之前的膳食对话')

    def test_cross_owner_conversations_plans_jobs_and_logs_are_inaccessible(self):
        _, a = self.turn('我的菜单')
        plan = self.client.post('/api/journal-plans', json={'conversation_id': a['conversation_id'], 'revision_id': a['current_revision_id'], 'start_date': '2026-10-28'}).json()
        with TestClient(self.app) as other:
            other.post('/api/auth/guest')
            self.assertEqual(other.get('/api/conversations/'+a['conversation_id']).status_code, 404)
            self.assertEqual(other.post('/api/conversations/'+a['conversation_id']+'/activate').status_code, 404)
            self.assertEqual(other.post('/api/plans', json={'conversation_id': a['conversation_id'], 'text': '规划', 'settings': a['settings']}).status_code, 404)
            self.assertEqual(other.post('/api/journal-plans', json={'conversation_id': a['conversation_id'], 'revision_id': a['current_revision_id'], 'start_date': '2026-10-28'}).status_code, 404)
            self.assertEqual(other.get('/api/journal-plans').json(), [])
            meal = a['revisions'][0]['meals'][0]
            self.assertEqual(other.post('/api/journal-plans/'+plan['id']+'/food-logs', json={'meal_id': meal['id'], 'member_id': a['members'][0]['id'], 'title': '早餐', 'date': '2026-10-28', 'meal_type': '早餐', 'items': [{'ingredient_id': '大米', 'quantity': 90}]}).status_code, 404)

    def test_import_is_snapshot_idempotent_and_actual_food_is_counted_once(self):
        _, a = self.turn('两天菜单', {'people': 2, 'days': 2, 'budget': 500})
        revision = a['revisions'][0]
        payload = {'conversation_id': a['conversation_id'], 'revision_id': revision['id'], 'start_date': '2026-10-28'}
        before = self.client.get('/api/analytics/weekly').json()
        first = self.client.post('/api/journal-plans', json=payload)
        self.assertEqual(first.status_code, 200, first.text)
        plan = first.json()
        self.assertEqual(self.client.post('/api/journal-plans', json=payload).json()['id'], plan['id'])
        self.assertEqual(len(self.client.get('/api/journal-plans').json()), 1)
        self.assertEqual(self.client.get('/api/food-logs').json(), [])
        self.assertEqual(self.client.get('/api/analytics/weekly').json(), before)
        # Later changes to conversation settings cannot alter the saved revision/member snapshot.
        ctx = self.store.load('')
        ctx.settings.budget = 700
        ctx.members[0].name = '后来改名'
        self.seed(ctx)
        saved = self.client.get('/api/journal-plans').json()[0]
        self.assertEqual(saved['context']['settings']['budget'], 500)
        self.assertNotEqual(saved['context']['members'][0]['name'], '后来改名')
        self.assertEqual(len(saved['context']['revisions'][0]['meals']), 6)
        meal = revision['meals'][3]
        log = {'meal_id': meal['id'], 'member_id': a['members'][0]['id'], 'title': '实际早餐', 'date': '2026-10-29', 'meal_type': meal['meal_type'], 'items': [{'ingredient_id': '大米', 'quantity': 50}]}
        response = self.client.post('/api/journal-plans/'+plan['id']+'/food-logs', json=log)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.client.post('/api/journal-plans/'+plan['id']+'/food-logs', json=log).json()['id'], response.json()['id'])
        self.assertEqual(len(self.client.get('/api/food-logs').json()), 1)
        self.assertGreater(response.json()['nutrition']['kcal'], 0)
        log['member_id'] = a['members'][1]['id']
        self.assertEqual(self.client.post('/api/journal-plans/'+plan['id']+'/food-logs', json=log).status_code, 200)
        self.assertEqual(len(self.client.get('/api/food-logs').json()), 2)
        log['member_id'] = 'unknown'
        self.assertEqual(self.client.post('/api/journal-plans/'+plan['id']+'/food-logs', json=log).status_code, 422)

    def test_explicit_numeric_conflict_clarifies_without_changing_conditions(self):
        self.turn('初始菜单', {'people': 2, 'budget': 300})
        self.provider.decision = Decision(intent='plan', settings_patch={'budget': 500})
        result, after = self.turn('预算500元', {'people': 2, 'budget': 200}, settings_patch={'budget': 200})
        self.assertEqual(result['status'], 'clarify')
        self.assertIn('请确认', result['reply'])
        self.assertEqual(after['settings']['budget'], 300)
        self.assertEqual(len(after['revisions']), 1)

    def test_text_changes_default_conditions_without_false_conflict(self):
        self.provider.decision = Decision(intent='plan', settings_patch={'days': 2})
        result, ctx = self.turn('生成两天菜单', {'people': 1, 'days': 1, 'budget': 500}, settings_patch={})
        self.assertEqual(result['status'], 'committed')
        self.assertEqual(ctx['settings']['days'], 2)

    def test_job_is_bound_to_submitted_conversation(self):
        _, first = self.turn('初始菜单')
        second = self.client.post('/api/conversations').json()
        result = self.job({'conversation_id': first['conversation_id'], 'text': '继续第一段', 'settings': first['settings'], 'settings_patch': {}})
        self.assertEqual(self.client.get('/api/plans/history').json()['conversation_id'], second['conversation_id'])
        self.assertEqual(self.client.get('/api/conversations/'+second['conversation_id']).json()['messages'], [])
        self.assertEqual(self.client.get('/api/conversations/'+first['conversation_id']).json()['current_revision_id'], result['revision_id'])

    def test_assistant_reset_uses_only_client_context_and_never_persists(self):
        seen = []
        def answer(ctx, text, evidence, dispatch):
            seen.append([m.content for m in ctx.messages])
            return '临时回答'
        self.provider.answer_assistant = answer
        self.turn('主对话不能混入小助手')
        settings = {'people': 1, 'budget': 120}
        self.job({'text': '第一次提问', 'settings': settings, 'assistant': True, 'command': 'question', 'assistant_history': [{'id': 'a', 'role': 'user', 'content': '临时旧消息'}]})
        self.job({'text': '开启新对话后提问', 'settings': settings, 'assistant': True, 'command': 'question', 'assistant_history': []})
        self.assertIn('临时旧消息', seen[0])
        self.assertNotIn('临时旧消息', seen[1])
        self.assertNotIn('主对话不能混入小助手', seen[1])
        with self.app.state.db() as db:
            persisted = json.dumps([e.data for e in db.scalars(select(Entry))], ensure_ascii=False)
        self.assertNotIn('临时旧消息', persisted)
        self.assertNotIn('临时回答', persisted)
        self.assertEqual(self.app.state.assistant_jobs, {})

    def test_running_request_blocks_creation_and_switching(self):
        cid = self.client.get('/api/plans/history').json()['conversation_id']
        entered, release = threading.Event(), threading.Event()
        def answer(*args):
            entered.set()
            release.wait(10)
            return '完成'
        self.provider.answer_assistant = answer
        response = self.client.post('/api/plans', json={'text': '临时请求', 'settings': {'people': 1}, 'assistant': True, 'command': 'question'})
        self.assertEqual(response.status_code, 202)
        try:
            self.assertTrue(entered.wait(5))
            self.assertEqual(self.client.post('/api/conversations').status_code, 409)
            self.assertEqual(self.client.post('/api/conversations/'+cid+'/activate').status_code, 409)
        finally:
            release.set()

    def test_undo_chain_and_pending_questions_stay_inside_conversation(self):
        first, a = self.turn('第一段初稿')
        second, a = self.turn('第一段更新')
        cid = a['conversation_id']
        b = self.client.post('/api/conversations').json()
        undone, _ = self.turn('撤销上次修改', command='undo')
        self.assertNotEqual(undone['status'], 'committed')
        self.provider.decision = Decision(intent='clarify', questions=['第二段的问题'], questions_resolved=True)
        _, pending = self.turn('先确认条件')
        self.assertEqual(pending['pending_questions'], ['第二段的问题'])
        self.client.post('/api/conversations/'+cid+'/activate')
        restored, a = self.turn('撤销上次修改', command='undo')
        self.assertEqual(restored['revision_id'], first['revision_id'])
        self.assertNotEqual(restored['revision_id'], second['revision_id'])
        self.assertNotIn('第二段的问题', a['pending_questions'])
        self.assertEqual(self.client.get('/api/conversations/'+b['conversation_id']).json()['pending_questions'], ['第二段的问题'])
