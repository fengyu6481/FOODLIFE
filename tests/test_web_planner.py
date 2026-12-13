"""Replay planner loops through the same HTTP/job seam as the website."""
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
from fastapi.testclient import TestClient
from food_agent.conversation import ConversationService
from food_agent.domain import Decision, PlanningContext, Requirement
from food_agent.storage import Store
from web_api.app import create_app, ContextStore
from web_api.database import Session
from sqlalchemy import select
from test_conversation import FakeProvider

class PlannerAPITests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.metadata=Store(Path(self.temp.name)/"metadata.sqlite3")
        self.provider=FakeProvider()
        self.env=patch.dict(os.environ,{"DEEPSEEK_API_KEY":"test-only"});self.env.start();self.addCleanup(self.env.stop)
        self.factory=patch("web_api.app.ConversationService", side_effect=lambda **kw:ConversationService(store=self.metadata,provider=self.provider));self.factory.start();self.addCleanup(self.factory.stop)
        self.store_patch=patch("web_api.app.Store",return_value=self.metadata);self.store_patch.start();self.addCleanup(self.store_patch.stop)
        self.app=create_app("sqlite:///"+str(Path(self.temp.name)/"web.sqlite3"))
        self.client=TestClient(self.app);self.client.post("/api/auth/guest")
        with self.app.state.db() as db:
            self.owner=db.scalars(select(Session)).first().owner
        self.store=ContextStore(self.app.state.db,self.owner)
    def tearDown(self):
        self.client.close();self.app.state.executor.shutdown(wait=True);self.app.state.db.kw["bind"].dispose()
    def seed(self,context):
        lease,_=self.store.begin("","seed");self.store.finish("","seed",lease,context,None)
    def turn(self,text,settings=None,**extra):
        response=self.client.post("/api/plans",json={"text":text,"settings":settings or {"people":2,"budget":300},**extra})
        self.assertEqual(response.status_code,202,response.text)
        for _ in range(100):
            job=self.client.get("/api/jobs/"+response.json()["job_id"]).json()
            if job["status"] in ("completed","failed"):break
            time.sleep(.02)
        self.assertEqual(job["status"],"completed",job)
        return job["result"],self.client.get("/api/plans/history").json()
    def test_explicit_member_removal_does_not_repeat_protected_member_error(self):
        ctx=PlanningContext();ctx.members[1].allergies=["海鲜"]
        ctx.requirements=[Requirement(original="成员2不吃海鲜",interpretation="成员2海鲜过敏",member_ids=["member-2"],rule="exclude",value="海鲜")]
        self.seed(ctx)
        self.provider.decision=Decision(intent="plan",settings_patch={"people":1})
        result,history=self.turn("移除成员2，只保留我一个人，开始执行",{"people":1,"budget":300})
        self.assertEqual(result["status"],"committed",result["reply"])
        self.assertEqual(len(history["members"]),1)
        self.assertEqual(len(history["messages"]),2)
        self.assertIn("早餐",result["reply"])
    def test_direct_generation_resolves_soft_pending_questions_with_assumptions(self):
        ctx=PlanningContext();ctx.pending_questions=["偏好中餐还是西餐？","训练餐每天提供还是只在训练日？"]
        self.seed(ctx);self.provider.decision=Decision(intent="clarify",questions=ctx.pending_questions,reply="请补充信息")
        result,history=self.turn("不用再问，直接生成，没说的你决定")
        self.assertEqual(result["status"],"committed",result["reply"])
        self.assertFalse(history["pending_questions"])
        self.assertIn("假设",result["reply"])
    def test_preference_update_produces_plan_not_acknowledgement(self):
        self.provider.decision=Decision(intent="update",settings_patch={"preferences":["清淡"]},reply="已记下清淡")
        result,history=self.turn("清淡一点，优先用家里的食材")
        self.assertEqual(result["status"],"committed",result["reply"])
        self.assertEqual(len(history["messages"]),2)
        self.assertIn("午餐",result["reply"])

    def save_members(self):
        profile=self.client.get('/api/profile').json()
        profile['members']=[{'id':'saved-a','name':'甲','allergies':['海鲜']},
                            {'id':'saved-b','name':'乙','allergies':['花生']}]
        profile['settings']['people']=2
        self.assertEqual(self.client.patch('/api/profile',json=profile).status_code,200)

    def test_no_selection_does_not_load_profile(self):
        self.save_members()
        _,history=self.turn('按当前要求生成菜单',selected_member_ids=[])
        self.assertEqual(len(history['members']),2)
        self.assertTrue(all(not m['allergies'] for m in history['members']))
        self.assertEqual(history['selected_member_ids'],[])

    def test_partial_selection_and_deselect(self):
        self.save_members()
        _,history=self.turn('按当前要求生成菜单',selected_member_ids=['saved-a'])
        self.assertEqual(history['members'][0]['id'],'saved-a')
        self.assertEqual(history['members'][0]['allergies'],['海鲜'])
        self.assertFalse(history['members'][1]['allergies'])
        self.assertNotIn('saved-b',[m['id'] for m in history['members']])
        _,history=self.turn('按当前要求生成菜单',selected_member_ids=[])
        self.assertTrue(all(not m['allergies'] for m in history['members']))
        self.assertEqual(len(history['revisions']),2)
        self.assertEqual(history['revisions'][0]['context_snapshot']['members'][0]['id'],'saved-a')

    def test_selection_persists_without_erasing_chat_requirements(self):
        self.save_members()
        self.turn('按当前要求生成菜单',selected_member_ids=['saved-a'])
        ctx=self.store.load('')
        ctx.members[0].allergies.append('芹菜');self.seed(ctx)
        _,history=self.turn('按当前要求生成菜单',selected_member_ids=['saved-a'])
        self.assertIn('芹菜',history['members'][0]['allergies'])
        self.assertEqual(history['selected_member_ids'],['saved-a'])

    def test_invalid_selections_fail_without_context_changes(self):
        self.save_members()
        before=self.client.get('/api/plans/history').json()
        for ids in (['someone-elses-id'],['saved-a','saved-a'],['saved-a','saved-b']):
            self.app.state.rate.clear()
            response=self.client.post('/api/plans',json={'text':'生成','settings':{'people':1},'selected_member_ids':ids})
            for _ in range(100):
                job=self.client.get('/api/jobs/'+response.json()['job_id']).json()
                if job['status'] in ('completed','failed'):break
                time.sleep(.02)
            self.assertEqual(job['status'],'failed',job)
            self.assertEqual(self.client.get('/api/plans/history').json(),before)
