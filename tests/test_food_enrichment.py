"""Search-first supplements never replace local facts or invent provenance."""
from dataclasses import asdict, replace
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from food_agent.domain import EvidenceRecord
from food_agent.food_enrichment import Supplements, enrich
from food_agent.ingredients import Ingredient
from food_agent.storage import Store


class EnrichmentTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.repo = Mock(store=Store(Path(self.temp.name) / 'cache.sqlite3'), overrides={})
        self.food = Ingredient('sample', '调料', None, 'kg', (100, None, 20, 0),
                               name='测试原料', status='verified', source='local')
        self.provider = Mock()
        self.provider.structured.return_value = Supplements.model_validate({'items': [dict(
            ingredient_id='sample', kcal=999, protein=3, carbs=99, fat=50, price=15,
            basis='模型经验估算，按原料可食部每公斤，地区和零售价不确定', source_urls=[])]})
        self.evidence = Mock()
        self.evidence.retrieve.return_value = []

    def test_search_precedes_estimate_and_local_values_win(self):
        events = []
        self.evidence.retrieve.side_effect = lambda *a, **kw: events.append('search') or []
        response = self.provider.structured.return_value
        self.provider.structured.side_effect = lambda *a, **kw: events.append('estimate') or response
        selected, _, notes = enrich(self.provider, self.evidence, self.repo, {'sample': self.food}, [])
        self.assertEqual(events, ['search', 'estimate'])
        self.assertEqual(selected['sample'].nutrition, (100, 3, 20, 0))
        self.assertEqual(selected['sample'].price, 15)
        self.assertIn('模型经验估算（非联网核验）', notes[0])
        self.assertIsNone(self.food.price)

    def test_cache_retains_estimate_labels_and_avoids_network(self):
        first = enrich(self.provider, self.evidence, self.repo, {'sample': self.food}, [])
        second = enrich(self.provider, self.evidence, self.repo, {'sample': self.food}, [])
        self.assertEqual(first, second)
        self.assertEqual(self.provider.structured.call_count, 1)
        self.assertEqual(self.evidence.retrieve.call_count, 1)

    def test_complete_local_food_skips_search(self):
        complete = replace(self.food, price=10, nutrition=(100, 1, 20, 0), sodium_mg=3)
        result = enrich(self.provider, self.evidence, self.repo, {'sample': complete}, [])
        self.assertEqual(result[0]['sample'], complete)
        self.provider.structured.assert_not_called()
        self.evidence.retrieve.assert_not_called()

    def test_fabricated_url_rejected_before_overlay(self):
        self.provider.structured.return_value.items[0].source_urls = ['https://example.org/invented']
        with self.assertRaisesRegex(ValueError, '未检索'):
            enrich(self.provider, self.evidence, self.repo, {'sample': self.food}, [])
        self.assertFalse(self.repo.overrides)

    def test_web_estimates_keep_evidence(self):
        evidence = EvidenceRecord(id='web-test', title='测试价格', passage='测试用价格片段',
                                  url='https://example.org/price', kind='web')
        self.evidence.retrieve.return_value = [evidence]
        self.provider.structured.return_value.items[0].source_urls = [evidence.url]
        _, records, notes = enrich(self.provider, self.evidence, self.repo, {'sample': self.food}, [])
        self.assertEqual(records, [evidence])
        self.assertIn('检索辅助估算', notes[0])

    def test_unknown_id_never_enters_overlay(self):
        self.provider.structured.return_value.items[0].ingredient_id = 'unknown'
        with self.assertRaisesRegex(ValueError, '未请求'):
            enrich(self.provider, self.evidence, self.repo, {'sample': self.food}, [])
        self.assertFalse(self.repo.overrides)

    def test_each_food_gets_its_own_search(self):
        other = replace(self.food, id='another', name='另一种原料')
        enrich(self.provider, self.evidence, self.repo, {'sample': self.food, 'another': other}, [])
        queries = [c.args[0] for c in self.evidence.retrieve.call_args_list]
        self.assertEqual(len(queries), 2)
        self.assertIn('测试原料', queries[0])
        self.assertNotIn('另一种原料', queries[0])
        self.assertIn('另一种原料', queries[1])

    def test_large_plan_batches_without_dropping_foods(self):
        foods = {str(n): replace(self.food, id=str(n)) for n in range(65)}
        def supplement(task, payload, schema):
            return Supplements.model_validate({'items': [dict(ingredient_id=i['id'], protein=3,
                price=15, sodium_mg=4, basis='模型经验估算') for i in payload['foods']]})
        self.provider.structured.side_effect = supplement
        result, _, notes = enrich(self.provider, self.evidence, self.repo, foods, [])
        self.assertEqual(len(notes), 65)
        self.assertEqual(len(self.repo.overrides), 65)
        self.assertTrue(all(i.price == 15 for i in result.values()))
        self.assertEqual(self.provider.structured.call_count, 6)

    def test_search_failure_can_use_labeled_model_estimate(self):
        self.evidence.retrieve.side_effect = RuntimeError('offline')
        result, _, notes = enrich(self.provider, self.evidence, self.repo, {'sample': self.food}, [])
        self.assertEqual(result['sample'].price, 15)
        self.assertIn('非联网核验', notes[0])

    def test_impossible_combined_macros_rejected_before_cache(self):
        self.provider.structured.return_value.items[0].protein = 99
        with self.assertRaisesRegex(ValueError, '宏量'):
            enrich(self.provider, self.evidence, self.repo, {'sample': self.food}, [])
        self.assertFalse(self.repo.overrides)

    def test_snapshot_restores_only_same_version_and_clears_between_users(self):
        from food_agent.knowledge import IngredientRepository
        from food_agent.domain import PlanRevision
        repo = IngredientRepository(self.repo.store)
        estimate = replace(self.food, price=15, nutrition=(100, 3, 20, 0),
                           sodium_mg=2, status='estimated', source='estimated source')
        revision = PlanRevision(request='test', meals=[], context_snapshot={'food_estimates': [asdict(estimate)]},
                                audit={})
        with patch('food_agent.food_database.demo_mode', return_value=False), \
             patch('food_agent.knowledge.LocalIngredientRepository.all', return_value=[self.food]):
            repo.use_snapshot(revision)
            self.assertEqual(repo.all()[0].price, 15)
            self.assertEqual(repo.all()[0].nutrition, (100, 3, 20, 0))
            repo.use_snapshot(None)
            self.assertFalse(repo.overrides)
            self.assertIsNone(repo.all()[0].price)
            revision.context_snapshot['food_estimates'][0]['data_version'] = 'old'
            repo.use_snapshot(revision)
            self.assertFalse(repo.overrides)
