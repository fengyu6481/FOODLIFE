import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
from fastapi.testclient import TestClient
from food_agent.conversation import ConversationService
from food_agent.domain import Decision
from food_agent.storage import Store
from web_api.app import create_app
from web_api.database import Entry
from sqlalchemy import select

class AnswerProvider:
    name = "Scripted API regression provider"
    usage = {}
    def interpret(self, context, text):
        return Decision(intent="plan")
    def answer(self, context, text, evidence, dispatch):
        return "测试回答：" + text
    answer_assistant = answer

class WebChatTests(unittest.TestCase):
    def test_assistant_history_is_volatile_without_changing_planner(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder)/"metadata.sqlite3")
            def svc(*args, **kwargs):
                return ConversationService(store=store, provider=AnswerProvider())
            with patch.dict(os.environ, {"DEEPSEEK_API_KEY":"test-only"}), patch("web_api.app.ConversationService", side_effect=svc), patch("web_api.app.Store", return_value=store):
                app = create_app("sqlite:///"+str(Path(folder)/"web.sqlite3"))
                self.addCleanup(app.state.db.kw["bind"].dispose)
                with TestClient(app) as client:
                    self.assertEqual(client.post("/api/auth/guest").status_code,200)
                    before = client.get("/api/plans/history").json()
                    replies=[]
                    for text in ("请给我营养建议", "直接替换所有菜单"):
                        response=client.post("/api/plans",json={"text":text,"settings":{"people":5,"budget":999},"command":"question","assistant":True})
                        self.assertEqual(response.status_code,202,response.text)
                        job=response.json()["job_id"]
                        for _ in range(100):
                            result=client.get("/api/jobs/"+job).json()
                            if result["status"] in ("completed","failed"): break
                            time.sleep(.03)
                        self.assertEqual(result["status"],"completed",result)
                        replies.append(result["result"]["reply"])
                    history=client.get("/api/plans/history").json()
                    self.assertEqual(history["assistant_messages"],[])
                    self.assertEqual(replies[-1],"测试回答：直接替换所有菜单")
                    with app.state.db() as db:
                        serialized=str([r.data for r in db.scalars(select(Entry))])
                        self.assertNotIn('直接替换所有菜单',serialized)
                    self.assertEqual(app.state.assistant_jobs,{})
                    for key in ("messages","settings","revisions","current_revision_id"):
                        self.assertEqual(before[key],history[key],key)
                app.state.executor.shutdown(wait=True)
                app.state.db.kw["bind"].dispose()
