"""Synthetic fixtures test calculations and isolation, not model accuracy."""
from datetime import date
from io import BytesIO
import json
import os
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient
from PIL import Image
from food_agent.photo_nutrition import PhotoProvider, PhotoError, PhotoFood, PhotoPrediction, calculate
from food_agent.ingredients import Ingredient
from web_api.app import create_app


def food(name='熟米饭', state='cooked', quantity=200, unit='g', **nutrients):
    return PhotoFood(name=name, state=state, quantity=quantity, unit=unit, portion='一碗',
                     per_100={'kcal':130,'protein':2.5,'carbs':28,'fat':.3, **nutrients})


def png():
    stream=BytesIO(); Image.new('RGB',(30,30),'white').save(stream,format='PNG'); return stream.getvalue()


class CalculationTests(unittest.TestCase):
    def setUp(self):
        self.rice=Ingredient('rice','主食',1,'kg',(350,7,78,1),name='生米',aliases=('大米',))

    def test_cooked_weight_never_uses_raw_rice(self):
        cooked=food(name='大米')
        result=calculate(PhotoPrediction(foods=[cooked]),[self.rice])
        self.assertEqual(result['nutrition']['kcal'],260)
        self.assertIsNone(result['foods'][0]['ingredient_id'])

    def test_explicit_raw_alias_uses_catalogue(self):
        result=calculate(PhotoPrediction(foods=[food('大米','raw')]),[self.rice])
        self.assertEqual(result['nutrition']['kcal'],700)
        self.assertEqual(result['foods'][0]['ingredient_id'],'rice')

    def test_multiple_foods_liquid_and_half_portion(self):
        prediction=PhotoPrediction(foods=[food(),food('牛奶','ready',250,'ml',kcal=60)])
        result=calculate(prediction,[],.5)
        self.assertEqual(result['nutrition']['kcal'],205)
        self.assertEqual(result['foods'][1]['quantity'],250)

    def test_missing_does_not_become_zero(self):
        result=calculate(PhotoPrediction(foods=[food(protein=None),food('鸡肉')]),[])
        self.assertIsNone(result['nutrition']['protein'])
        self.assertEqual(result['nutrition']['kcal'],520)

    def test_no_food_or_all_unknown_is_not_zero(self):
        for prediction in (PhotoPrediction(),PhotoPrediction(foods=[food(kcal=None,protein=None,carbs=None,fat=None)])):
            with self.assertRaises(PhotoError): calculate(prediction,[])

    def test_unit_mismatch_does_not_convert_density(self):
        result=calculate(PhotoPrediction(foods=[food('大米','raw',200,'ml')]),[self.rice])
        self.assertIsNone(result['foods'][0]['ingredient_id'])

    def test_invalid_numeric_outputs_rejected(self):
        for value in (0,-1,float('nan'),float('inf'),10001):
            with self.subTest(value=value), self.assertRaises(ValueError): food(quantity=value)


class ProviderTests(unittest.TestCase):
    def test_missing_vision_key_never_uses_text_key(self):
        with patch.dict(os.environ,{'DEEPSEEK_API_KEY':'planner-key','DEEPSEEK_VISION_API_KEY':''}):
            with self.assertRaises(PhotoError) as error: PhotoProvider().predict(image=png())
            self.assertEqual(error.exception.status,503)

    def test_image_bytes_and_dedicated_config(self):
        client=Mock()
        client.chat.completions.create.return_value=SimpleNamespace(choices=[SimpleNamespace(finish_reason='stop',message=SimpleNamespace(content=PhotoPrediction(foods=[food()]).model_dump_json()))])
        with patch.dict(os.environ,{'DEEPSEEK_API_KEY':'planner-key','DEEPSEEK_VISION_API_KEY':'vision-key','DEEPSEEK_VISION_BASE_URL':'https://vision.example/v1'}),patch('openai.OpenAI',return_value=client) as factory:
            PhotoProvider().predict(image=png())
        self.assertEqual(factory.call_args.kwargs['api_key'],'vision-key')
        self.assertEqual(factory.call_args.kwargs['base_url'],'https://vision.example/v1')
        blocks=client.chat.completions.create.call_args.kwargs['messages'][1]['content']
        self.assertTrue(blocks[1]['image_url']['url'].startswith('data:image/jpeg;base64,'))

    def test_invalid_or_oversize_image_never_calls_provider(self):
        client=Mock()
        for data in (b'invalid',b'x'*(2*1024*1024+1)):
            with self.assertRaises(ValueError): PhotoProvider(client).predict(image=data)
        client.chat.completions.create.assert_not_called()

    def test_safe_error_classification(self):
        for status,expected in ((401,503),(403,503),(429,429),(500,502)):
            client=Mock(); error=RuntimeError('secret-provider-payload');error.status_code=status
            client.chat.completions.create.side_effect=error
            with self.subTest(status=status),self.assertRaises(PhotoError) as caught:
                PhotoProvider(client).predict(image=png())
            self.assertEqual(caught.exception.status,expected)
            self.assertNotIn('secret',str(caught.exception))
        client=Mock();client.chat.completions.create.side_effect=TimeoutError('sensitive')
        with self.assertRaises(PhotoError) as caught: PhotoProvider(client).predict(image=png())
        self.assertEqual(caught.exception.status,504)

    def test_invalid_json_and_truncation_rejected(self):
        for content,finish in (('invalid','stop'),('{"foods":[]}', 'length')):
            client=Mock();client.chat.completions.create.return_value=SimpleNamespace(choices=[SimpleNamespace(finish_reason=finish,message=SimpleNamespace(content=content))])
            with self.assertRaises(PhotoError): PhotoProvider(client).predict(image=png())


class PhotoAPITests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.app=create_app('sqlite:///'+str(Path(self.temp.name)/'web.sqlite3'))
        self.client=TestClient(self.app);self.client.post('/api/auth/guest')
        self.provider=patch('web_api.app.PhotoProvider');self.mock=self.provider.start();self.addCleanup(self.provider.stop)
        self.mock.return_value.predict.return_value=PhotoPrediction(foods=[food()],assumptions=['包含典型用油，不另重复添加'])

    def tearDown(self):
        self.client.close();self.app.state.executor.shutdown(wait=True);self.app.state.db.kw['bind'].dispose()

    def analyze(self, client=None):
        response=(client or self.client).post('/api/food-images/analyze',files={'file':('meal.png',png(),'image/png')})
        self.assertEqual(response.status_code,200,response.text);return response.json()

    def body(self,key):
        return {'title':'测试午餐','date':date.today().isoformat(),'meal_type':'午餐','image_estimate_id':key,'request_id':'synthetic-log-0001'}

    def test_upload_immediately_returns_nutrition_without_items(self):
        result=self.analyze();self.assertEqual(result['nutrition']['kcal'],260)
        self.assertFalse(result['measured']);self.assertEqual(result['source'],'照片估算')

    def test_fraction_and_quantity_refinements_do_not_compound(self):
        first=self.analyze()
        half=self.client.post('/api/food-images/'+first['id']+'/refine',json={'consumed_fraction':.5})
        self.assertEqual(half.status_code,200,half.text);self.assertEqual(half.json()['nutrition']['kcal'],130)
        again=self.client.post('/api/food-images/'+half.json()['id']+'/refine',json={'consumed_fraction':.5})
        self.assertEqual(again.json()['nutrition']['kcal'],130)
        self.assertEqual(self.mock.return_value.predict.call_count,1)
        full=self.client.post('/api/food-images/'+half.json()['id']+'/refine',json={'consumed_fraction':1})
        self.assertEqual(full.status_code,200,full.text)
        self.assertEqual(full.json()['nutrition']['kcal'],260)

    def test_note_only_preserves_consumed_fraction(self):
        first=self.analyze()
        half=self.client.post('/api/food-images/'+first['id']+'/refine',json={'consumed_fraction':.5}).json()
        updated=self.client.post('/api/food-images/'+half['id']+'/refine',json={'note':'少油'})
        self.assertEqual(updated.status_code,200,updated.text)
        self.assertEqual(updated.json()['consumed_fraction'],.5)

    def test_changed_name_uses_model_and_failure_preserves_snapshot(self):
        first=self.analyze();edited=food('蛋炒饭').model_dump()
        self.mock.return_value.predict.side_effect=PhotoError('暂不可用',502)
        response=self.client.post('/api/food-images/'+first['id']+'/refine',json={'foods':[edited]})
        self.assertEqual(response.status_code,502)
        saved=self.client.post('/api/food-logs',json=self.body(first['id']))
        self.assertEqual(saved.status_code,200,saved.text);self.assertEqual(saved.json()['nutrition']['kcal'],260)

    def test_same_name_cannot_override_saved_density(self):
        first=self.analyze();edited=food(kcal=999).model_dump();edited['quantity']=100
        response=self.client.post('/api/food-images/'+first['id']+'/refine',json={'foods':[edited]})
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(response.json()['nutrition']['kcal'],130)

    def test_photo_log_is_idempotent_and_snapshot_stays_stable(self):
        first=self.analyze();body=self.body(first['id'])
        one=self.client.post('/api/food-logs',json=body);two=self.client.post('/api/food-logs',json=body)
        self.assertEqual(one.status_code,200,one.text);self.assertEqual(one.json()['id'],two.json()['id'])
        self.client.post('/api/food-images/'+first['id']+'/refine',json={'consumed_fraction':.5})
        logs=self.client.get('/api/food-logs').json();self.assertEqual(len(logs),1)
        self.assertEqual(logs[0]['nutrition']['kcal'],260)
        weekly=self.client.get('/api/analytics/weekly').json()['days'][-1]
        self.assertEqual(weekly['count'],1);self.assertEqual(weekly['kcal'],260)

    def test_cross_user_refine_and_save_denied(self):
        first=self.analyze()
        with TestClient(self.app) as other:
            other.post('/api/auth/guest')
            self.assertEqual(other.post('/api/food-logs',json=self.body(first['id'])).status_code,404)
            self.assertEqual(other.post('/api/food-images/'+first['id']+'/refine',json={'consumed_fraction':.5}).status_code,404)

    def test_legacy_manual_records_remain_supported(self):
        row=next(i for i in self.app.state.catalog.values() if i.planning_ready)
        body={'title':'手工','date':date.today().isoformat(),'meal_type':'午餐','items':[{'ingredient_id':row.id,'quantity':50}]}
        self.assertEqual(self.client.post('/api/food-logs',json=body).status_code,200)
        body['items']=[]
        self.assertEqual(self.client.post('/api/food-logs',json=body).status_code,422)

    def test_no_food_and_provider_errors_do_not_save_fake_zero(self):
        self.mock.return_value.predict.return_value=PhotoPrediction(message='没有食物')
        response=self.client.post('/api/food-images/analyze',files={'file':('blank.png',png(),'image/png')})
        self.assertEqual(response.status_code,422)
        self.assertEqual(self.client.get('/api/food-logs').json(),[])

    def test_planner_task_overlaps_image_analysis(self):
        entered=threading.Event();release=threading.Event()
        from food_agent.conversation import ConversationService
        from food_agent.storage import Store
        from test_web_chat import AnswerProvider
        class BlockingService(ConversationService):
            def handle_turn(self,*args,**kw):
                entered.set()
                if not release.wait(10): raise RuntimeError('test timeout')
                return super().handle_turn(*args,**kw)
        store=Store(Path(self.temp.name)/'metadata.sqlite3')
        with patch.dict(os.environ,{'DEEPSEEK_API_KEY':'test-key'}),patch('web_api.app.Store',return_value=store),patch('web_api.app.ConversationService',side_effect=lambda **kw:BlockingService(store=store,provider=AnswerProvider())):
            response=self.client.post('/api/plans',json={'text':'离线基础演示','settings':{'people':1},'offline':True})
            self.assertEqual(response.status_code,202,response.text)
            try:
                self.assertTrue(entered.wait(5),self.client.get('/api/jobs/'+response.json()['job_id']).json())
                before=self.client.get('/api/plans/history').json()
                self.analyze()
                self.assertEqual(self.client.get('/api/plans/history').json(),before)
                self.assertEqual(self.client.get('/api/jobs/'+response.json()['job_id']).json()['status'],'running')
            finally: release.set()
            for _ in range(100):
                job=self.client.get('/api/jobs/'+response.json()['job_id']).json()
                if job['status'] in ('completed','failed'):break
                time.sleep(.02)
            self.assertEqual(job['status'],'completed',job)
