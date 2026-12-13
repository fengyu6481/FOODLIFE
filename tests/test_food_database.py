"""Isolated, explicitly synthetic catalogue fixtures; never production records."""
from copy import deepcopy
from dataclasses import asdict
from datetime import date
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from food_agent.food_database import FoodCatalog, NUTRIENTS, import_bundle, validate_bundle
from food_agent.ingredients import Ingredient, LocalIngredientRepository
from food_agent.domain import Dish, Meal, PlanningContext, Portion
from food_agent.plan_tools import audit_plan


def synthetic_bundle():
    def ingredient(key, unit='g'):
        return dict(id=key, name=key, aliases=[], unit=unit, group='主食', category='谷物',
                    status='estimated', source_url='https://example.org/synthetic-fixture',
                    nutrition_ready=True, **dict(zip(NUTRIENTS, [100, 4, 20, 0, 1, None, None, 0, 5, 1])))
    rows = [ingredient('solid'), ingredient('liquid', 'ml'), ingredient('missing'), ingredient('pending')]
    rows[2].update(protein_g=None, nutrition_ready=False)
    rows[3].update(status='pending', nutrition_ready=False)
    price = dict(ingredient_id='solid', cost_ready=True, normalized_price=10, normalized_unit='kg',
                 source_url='https://example.org/synthetic-price', status='estimated')
    return dict(ingredients=rows, prices=[price], recipes=[dict(id='two-servings', servings=2,
                    ingredients=[dict(ingredient_id='solid', unit='g', amount=200)])],
                knowledge=[dict(id='excerpt', document_id='doc', title='synthetic', passage='test only')],
                documents=[dict(id='doc')], aliases=[dict(alias='旧标识', ingredient_id='solid'),
                    dict(alias='歧义', ingredient_id='solid'), dict(alias='歧义', ingredient_id='liquid')],
                price_history=[], evidence=[], manifest=dict(version='synthetic-test-only', counts={}))


class CatalogueTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'food.sqlite3'
        self.bundle = synthetic_bundle()
        import_bundle(self.bundle, self.path)
        self.catalog = FoodCatalog(self.path)

    def test_reimport_is_idempotent_and_readers_release_windows_handle(self):
        before = self.catalog.manifest()['content_sha256']
        self.catalog.records('ingredients')
        import_bundle(self.bundle, self.path)
        self.assertEqual(before, self.catalog.manifest()['content_sha256'])
        self.assertEqual(len(self.catalog.records('ingredients')), 4)

    def test_failed_validation_preserves_database(self):
        before = self.path.read_bytes()
        invalid = deepcopy(self.bundle)
        invalid['ingredients'].append(invalid['ingredients'][0])
        with self.assertRaises(ValueError):
            import_bundle(invalid, self.path)
        self.assertEqual(before, self.path.read_bytes())
        self.assertFalse(list(self.path.parent.glob('food-import-*')))

    def test_failed_transaction_preserves_database(self):
        before = self.path.read_bytes()
        with patch('food_agent.food_database.json.dumps', side_effect=RuntimeError('synthetic import failure')):
            with self.assertRaises(RuntimeError):
                import_bundle(self.bundle, self.path)
        self.assertEqual(before, self.path.read_bytes())
        self.assertFalse(list(self.path.parent.glob('food-import-*')))

    def test_foreign_keys_and_unique_price(self):
        with sqlite3.connect(self.path) as db:
            db.execute('PRAGMA foreign_keys=ON')
            self.assertFalse(db.execute('PRAGMA foreign_key_check').fetchall())
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("INSERT INTO prices VALUES ('solid','{}')")
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("INSERT INTO prices VALUES ('unknown','{}')")

    def test_explicit_alias_and_ambiguity(self):
        self.assertEqual(self.catalog.resolve('旧标识'), 'solid')
        for key in ('歧义', 'unknown'):
            with self.assertRaises(ValueError):
                self.catalog.resolve(key)

    def test_candidates_vary_major_foods_and_keep_explicit_name_match(self):
        base = self.bundle['recipes'][0]
        rows=[]
        for n in range(6):
            rows.append({**deepcopy(base),'id':str(n),'name':'固体菜'+str(n), 'planning_ready':True})
        rows.append({**deepcopy(base),'id':'other','name':'液体汤', 'planning_ready':True,
            'ingredients':[dict(ingredient_id='liquid',unit='ml',amount=100)]})
        self.bundle['recipes']=rows
        import_bundle(self.bundle,self.path)
        selected=self.catalog.recipe_candidates({'solid','liquid'},limit=2)
        self.assertEqual({r['ingredients'][0]['ingredient_id'] for r in selected},{'solid','liquid'})
        named=self.catalog.recipe_candidates({'solid','liquid'},limit=1,query='今天想要液体汤')
        self.assertEqual(named[0]['name'],'液体汤')

    def test_true_zero_and_unknown_stay_distinct(self):
        result = self.catalog.estimate([dict(ingredient_id='solid', quantity=100)])
        self.assertEqual(result['nutrients']['fat_g'], 0)
        self.assertIsNone(result['nutrients']['fiber_g'])
        self.assertEqual(result['missing_nutrients']['fiber_g'], ['solid'])

    def test_missing_nutrient_and_price_invalidate_totals(self):
        result = self.catalog.estimate([dict(ingredient_id='solid', quantity=100), dict(ingredient_id='missing', quantity=100)])
        self.assertIsNone(result['nutrients']['protein_g'])
        self.assertEqual(result['nutrients']['kcal'], 200)
        self.assertIsNone(result['cost'])
        self.assertEqual(result['missing_prices'], ['missing'])

    def test_pending_numbers_never_enter_estimates(self):
        result = self.catalog.estimate([dict(ingredient_id='pending', quantity=100)])
        self.assertTrue(all(v is None for v in result['nutrients'].values()))

    def test_explicit_g_ml_and_multiple_servings(self):
        whole = self.catalog.estimate([dict(ingredient_id='solid', quantity=200, unit='g')])
        serving = self.catalog.estimate([dict(ingredient_id='solid', quantity=100)])
        self.assertEqual(whole['cost'], 2*serving['cost'])
        self.assertEqual(whole['nutrients']['kcal'], 2*serving['nutrients']['kcal'])
        self.assertEqual(self.catalog.estimate([dict(ingredient_id='liquid', quantity=250, unit='ml')])['nutrients']['kcal'], 250)
        with self.assertRaises(ValueError):
            self.catalog.estimate([dict(ingredient_id='solid', quantity=100, unit='ml')])

    def test_no_formal_fallback(self):
        with self.assertRaises(ValueError):
            FoodCatalog(self.path.parent / 'absent.sqlite3')

    def test_invalid_ready_and_nonfinite_servings_rejected(self):
        for mutate in (lambda b: b['recipes'][0].update(servings=float('nan')),
                       lambda b: b['ingredients'][2].update(nutrition_ready=True),
                       lambda b: b['prices'][0].update(normalized_unit='L')):
            invalid = deepcopy(self.bundle)
            mutate(invalid)
            with self.assertRaises(ValueError):
                validate_bundle(invalid)

    def test_audit_missing_values_multiday_multimember(self):
        with patch.dict(os.environ, FOOD_AGENT_FOOD_DB=str(self.path), FOOD_AGENT_CATALOG_MODE='formal'):
            ctx = PlanningContext()
            ctx.settings.days = 2
            meals = [Meal(day=day, meal_type=slot, dishes=[Dish(name='合成测试餐', steps=['仅测试计算'], prep_minutes=1,
                portions=[Portion(member_id=m.id, ingredients={'missing':100}) for m in ctx.members])])
                for day in (1,2) for slot in ('早餐','午餐','晚餐')]
            audit = audit_plan(ctx, meals, LocalIngredientRepository())
            self.assertTrue(audit.passed)  # Data gaps warn; no longer discard the menu.
            self.assertTrue(any('成本不完整' in note for note in audit.data))
            self.assertIsNone(audit.total_cost)
            for days in audit.member_daily.values():
                self.assertEqual(days['1'], [300, None, 60, 0])
                self.assertEqual(days['2'], [300, None, 60, 0])


class FormalAPITests(unittest.TestCase):
    def setUp(self):
        from fastapi.testclient import TestClient
        from web_api.app import create_app
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        path = Path(self.temp.name) / 'food.sqlite3'
        import_bundle(synthetic_bundle(), path)
        env = patch.dict(os.environ, FOOD_AGENT_FOOD_DB=str(path), FOOD_AGENT_CATALOG_MODE='formal', FOOD_AGENT_DATA_DIR=self.temp.name)
        env.start()
        self.addCleanup(env.stop)
        self.app = create_app('sqlite:///' + str(Path(self.temp.name) / 'users.sqlite3'))
        self.client = TestClient(self.app)
        self.addCleanup(self.app.state.db.kw['bind'].dispose)
        self.addCleanup(lambda: self.app.state.executor.shutdown(wait=True))
        self.addCleanup(self.client.close)
        self.client.post('/api/auth/guest')

    def test_actual_version_and_catalogue_status(self):
        health = self.client.get('/api/health').json()
        self.assertEqual(health['food_data_version'], 'synthetic-test-only')
        self.assertNotIn('演示', health['nutrition_source'])
        rows = {r['id']:r for r in self.client.get('/api/ingredients').json()}
        self.assertIsNone(rows['missing']['nutrition'][1])
        self.assertTrue(rows['missing']['planning_ready'])

    def test_logs_weekly_and_snapshot_preservation(self):
        body = dict(title='合成测试', date=date.today().isoformat(), meal_type='午餐', items=[dict(ingredient_id='missing', quantity=100)])
        response = self.client.post('/api/food-logs', json=body)
        self.assertEqual(response.status_code, 200, response.text)
        snapshot = response.json()['nutrition']
        self.assertIsNone(snapshot['protein'])
        self.assertIsNone(snapshot['cost'])
        self.assertFalse(snapshot['cost_complete'])
        weekly = self.client.get('/api/analytics/weekly').json()['days']
        self.assertIsNone(weekly[0]['kcal'])
        self.assertIsNone(weekly[-1]['protein'])
        self.assertEqual(weekly[-1]['kcal'], 100)
        self.assertEqual(self.client.get('/api/food-logs').json()[0]['nutrition'], snapshot)

    def test_estimate_resolves_legacy_and_rejects_unit_mismatch(self):
        response = self.client.post('/api/nutrition/estimate', json=dict(items=[dict(ingredient_id='旧标识', quantity=100)]))
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()['nutrition']['fat'], 0)
        response = self.client.post('/api/nutrition/estimate', json=dict(items=[dict(ingredient_id='solid', quantity=100, unit='ml')]))
        self.assertEqual(response.status_code, 422)

    def test_new_plan_food_roundtrips_log_inventory_without_cross_user_leak(self):
        from food_agent.domain import PlanRevision
        from web_api.database import Entry, Session
        from sqlalchemy import select
        food=Ingredient('extra-test','蔬菜',30,'kg',(40,3,8,.2),source='模型经验估算',
            name='合成库外菜',status='estimated',category='蔬菜',sodium_mg=5,data_version='synthetic-test-only')
        revision=PlanRevision(request='合成测试',meals=[],audit={},context_snapshot={'food_estimates':[asdict(food)]})
        context=PlanningContext(revisions=[revision],current_revision_id=revision.id)
        cookie=self.client.cookies.get('food_session')
        with self.app.state.db.begin() as db:
            session=db.get(Session,hashlib.sha256(cookie.encode()).hexdigest())
            owner=session.owner
            db.add(Entry(id=owner+':context',owner=owner,kind='context',data=context.model_dump(mode='json')))
        rows={r['id']:r for r in self.client.get('/api/plan-ingredients').json()}
        self.assertIn(food.id,rows)
        log=dict(title='库外菜测试',date=date.today().isoformat(),meal_type='午餐',
            items=[dict(ingredient_id=food.id,quantity=100,unit='g')])
        response=self.client.post('/api/food-logs',json=log)
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(response.json()['nutrition']['protein'],3)
        stock=self.client.post('/api/inventory',json=dict(ingredient_id=food.id,quantity=100,unit='g'))
        self.assertEqual(stock.status_code,200,stock.text)
        self.client.post('/api/auth/guest')
        self.assertNotIn(food.id,{r['id'] for r in self.client.get('/api/plan-ingredients').json()})
        self.assertEqual(self.client.post('/api/food-logs',json=log).status_code,422)


if __name__ == '__main__':
    unittest.main()
