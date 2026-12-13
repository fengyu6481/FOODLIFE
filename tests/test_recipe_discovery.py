from dataclasses import asdict
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from food_agent.domain import EvidenceRecord, PlanningContext, PlanRevision
from food_agent.ingredients import Ingredient
from food_agent.knowledge import IngredientRepository
from food_agent.recipe_discovery import (FoodIdentity, RequestedDishes, DiscoveredRecipe,
                                        discover, dynamic_food)
from food_agent.storage import Store


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.repo = IngredientRepository(Store(Path(self.temp.name)/'db.sqlite3'))
        self.base = Ingredient('rice', '主食', 5, 'kg', (350, 7, 78, 1), name='大米')
        self.repo.all = lambda: [self.base, *self.repo.overrides.values()]
        self.identity = FoodIdentity(name='净虾仁(生)', state='raw', category='水产',
            allergens=['甲壳类'], identity_basis='去头去壳生虾仁可食部，不是整虾购买重', ordinary_food=True, identity_certain=True)
        self.recipe = DiscoveredRecipe(name='虾仁焖饭', servings=2, prep_minutes=30,
            ingredients=[dict(ingredient_id='rice', amount=180, unit='g'),
                         dict(ingredient_id=self.identity.name, amount=200, unit='g')],
            steps=['将大米和净虾仁加水充分煮熟。'], new_foods=[self.identity],
            method='模型家常参考配方，未获取具体原方，估算整份生原料可食部')
        self.provider = Mock()
        self.provider.structured.side_effect = [RequestedDishes(names=['虾仁焖饭']), self.recipe, self.recipe]
        self.ep = Mock()
        self.ep.retrieve.return_value = []

    def test_unknown_dish_adds_separate_edible_food_and_searches_generic_name(self):
        hints, evidence, notes = discover(self.provider, self.ep, self.repo, PlanningContext(), '我想吃虾仁焖饭')
        self.assertEqual(hints[0]['name'], '虾仁焖饭')
        food = next(iter(self.repo.overrides.values()))
        self.assertIn('甲壳类', food.allergens)
        self.assertEqual(food.nutrition, (None,)*4)
        self.assertIsNone(food.price)
        self.assertEqual(hints[0]['ingredients'][1]['ingredient_id'], food.id)
        self.assertIn('虾仁焖饭', self.ep.retrieve.call_args.args[0])
        self.assertTrue(any(e.content_kind == 'generated_recipe' for e in evidence))
        self.assertIn('模型经验', notes[0])

    def test_fabricated_recipe_source_rejected_without_adding_food(self):
        self.recipe.source_urls = ['https://example.org/invented']
        with self.assertRaisesRegex(ValueError, '未检索'):
            discover(self.provider, self.ep, self.repo, PlanningContext(), '虾仁焖饭')
        self.assertFalse(self.repo.overrides)

    def test_mismatched_unit_rejected(self):
        self.recipe.ingredients[1].unit = 'ml'
        with self.assertRaisesRegex(ValueError, '单位'):
            discover(self.provider, self.ep, self.repo, PlanningContext(), '虾仁焖饭')
        self.assertFalse(self.repo.overrides)

    def test_retrieved_source_is_bound_by_id_without_model_copying_url(self):
        source = EvidenceRecord(id='web-carp', title='鲤鱼做法', passage='鱼充分煮熟',
                                url='https://example.org/%e9%b1%bc#recipe', kind='web')
        self.ep.retrieve.return_value = [source]
        self.recipe.source_evidence_ids = [source.id]
        hints, _, _ = discover(self.provider, self.ep, self.repo, PlanningContext(), '虾仁焖饭')
        self.assertEqual(hints[0]['source_urls'], [source.url])

    def test_equivalent_url_escape_case_and_fragment_use_retrieved_spelling(self):
        source = EvidenceRecord(id='web-carp', title='做法', passage='配料',
                                url='https://example.org/%e9%b1%bc#one', kind='web')
        self.ep.retrieve.return_value = [source]
        self.recipe.source_urls = ['https://EXAMPLE.org/%E9%B1%BC#two']
        hints, _, _ = discover(self.provider, self.ep, self.repo, PlanningContext(), '虾仁焖饭')
        self.assertEqual(hints[0]['source_urls'], [source.url])

    def test_encoded_reserved_separator_is_not_an_equivalent_source(self):
        self.ep.retrieve.return_value = [EvidenceRecord(id='web-a', title='做法',
            passage='配料', url='https://example.org/a%2Fb', kind='web')]
        self.recipe.source_urls = ['https://example.org/a/b']
        with self.assertRaisesRegex(ValueError, '未检索'):
            discover(self.provider, self.ep, self.repo, PlanningContext(), '虾仁焖饭')

    def test_invalid_source_can_be_repaired_with_actual_evidence_id(self):
        source = EvidenceRecord(id='web-retrieved', title='做法', passage='配料',
                                url='https://example.org/real', kind='web')
        self.ep.retrieve.return_value = [source]
        invalid = self.recipe.model_copy(deep=True)
        invalid.source_urls = ['https://example.org/invented']
        self.recipe.source_evidence_ids = [source.id]
        self.provider.structured.side_effect = [RequestedDishes(names=['虾仁焖饭']), invalid, self.recipe]
        hints, _, _ = discover(self.provider,self.ep,self.repo,PlanningContext(),'虾仁焖饭')
        self.assertEqual(hints[0]['source_urls'], [source.url])
        self.assertEqual(self.provider.structured.call_args.args[1]['allowed_source_urls'], [source.url])

    def test_unknown_ingredient_request_searches_and_registers_food(self):
        self.provider.structured.side_effect = [RequestedDishes(ingredient_names=['净虾仁']), self.recipe]
        hints, _, _ = discover(self.provider,self.ep,self.repo,PlanningContext(),'库存没有净虾仁，可以买来做')
        self.assertIn('净虾仁', self.ep.retrieve.call_args.args[0])
        self.assertEqual(hints[0]['requested_name'], '净虾仁')
        food = next(iter(self.repo.overrides.values()))
        from food_agent.plan_tools import allowed_pool
        self.assertIn(food.id, allowed_pool(PlanningContext(), self.repo))
        self.assertIsNone(food.price)

    def test_fabricated_evidence_id_cannot_enter_overlay(self):
        self.recipe.source_evidence_ids = ['web-invented']
        with self.assertRaisesRegex(ValueError, '未检索'):
            discover(self.provider,self.ep,self.repo,PlanningContext(),'虾仁焖饭')
        self.assertFalse(self.repo.overrides)

    def test_unsafe_or_uncertain_identity_cannot_enter(self):
        self.recipe.new_foods[0].ordinary_food = False
        with self.assertRaisesRegex(ValueError, '普通食品'):
            discover(self.provider, self.ep, self.repo, PlanningContext(), '虾仁焖饭')
        self.assertFalse(self.repo.overrides)

    def test_search_outage_still_allows_honest_experience_recipe(self):
        self.ep.retrieve.side_effect = RuntimeError('offline')
        hints, _, notes = discover(self.provider, self.ep, self.repo, PlanningContext(), '虾仁焖饭')
        self.assertEqual(len(hints), 1)
        self.assertIn('未获匹配网页', notes[0])

    def test_cached_recipe_restores_identity_without_search_or_model_recipe_call(self):
        discover(self.provider, self.ep, self.repo, PlanningContext(), '虾仁焖饭')
        self.repo.overrides.clear()
        self.provider.structured.side_effect = [RequestedDishes(names=['虾仁焖饭'])]
        hints, _, _ = discover(self.provider, self.ep, self.repo, PlanningContext(), '明天吃虾仁焖饭')
        self.assertEqual(len(hints), 1)
        self.assertEqual(self.ep.retrieve.call_count, 1)
        self.assertTrue(self.repo.overrides)

    def test_dynamic_identity_survives_revision_snapshot_and_does_not_leak(self):
        food = dynamic_food(self.identity, 'demo-v1')
        revision = PlanRevision(request='test', meals=[], audit={}, context_snapshot={'food_estimates':[asdict(food)]})
        repo = IngredientRepository(self.repo.store)
        with patch('food_agent.food_database.demo_mode', return_value=False), \
             patch('food_agent.knowledge.LocalIngredientRepository.all', return_value=[self.base]):
            repo.use_snapshot(revision)
            self.assertEqual(repo.resolve(food.name), food.id)
            self.assertIn(food.id, {i.id for i in repo.all()})
            repo.use_snapshot(None)
            self.assertNotIn(food.id, {i.id for i in repo.all()})

    def test_dynamic_allergen_blocks_family_menu(self):
        from food_agent.plan_tools import allowed_pool
        context = PlanningContext()
        context.settings.allergies = ['海鲜']
        food = dynamic_food(self.identity, 'demo-v1')
        self.repo.overrides[food.id] = food
        self.assertNotIn(food.id, allowed_pool(context, self.repo))

    def test_no_requested_dish_skips_search(self):
        self.provider.structured.side_effect = [RequestedDishes()]
        self.assertEqual(discover(self.provider,self.ep,self.repo,PlanningContext(),'随便做点家常菜'),([],[],[]))
        self.ep.retrieve.assert_not_called()

    def test_invalid_id_is_repaired_explicitly_without_fuzzy_matching(self):
        invalid = self.recipe.model_copy(deep=True)
        invalid.ingredients[0].ingredient_id = 'made-up-rice'
        self.provider.structured.side_effect = [RequestedDishes(names=['虾仁焖饭']), invalid, self.recipe]
        hints, _, _ = discover(self.provider,self.ep,self.repo,PlanningContext(),'虾仁焖饭')
        self.assertEqual(hints[0]['ingredients'][0]['ingredient_id'],'rice')
        self.assertIn('made-up-rice',self.provider.structured.call_args.args[1]['validation_error'])

    def test_new_food_can_have_explicit_reference_id(self):
        self.recipe.new_foods[0].reference_id = 'peeled-shrimp'
        self.recipe.ingredients[1].ingredient_id = 'peeled-shrimp'
        hints, _, _ = discover(self.provider,self.ep,self.repo,PlanningContext(),'虾仁焖饭')
        self.assertTrue(hints[0]['ingredients'][1]['ingredient_id'].startswith('extra-'))

    def test_divided_same_food_quantities_are_combined_without_unit_conversion(self):
        self.recipe.ingredients.append(self.recipe.ingredients[0].model_copy(update={'amount':20}))
        hints, _, _ = discover(self.provider,self.ep,self.repo,PlanningContext(),'虾仁焖饭')
        rice = [i for i in hints[0]['ingredients'] if i['ingredient_id']=='rice']
        self.assertEqual(len(rice),1)
        self.assertEqual(rice[0]['amount'],200)

    def test_failed_discovery_cannot_commit_a_named_dish_without_its_food(self):
        from food_agent.conversation import ConversationService
        from food_agent.domain import Decision
        service=ConversationService(store=self.repo.store,provider=self.provider,evidence=self.ep)
        with patch('food_agent.recipe_discovery.discover',side_effect=ValueError('单位错误')):
            result=service._plan(PlanningContext(),'虾仁焖饭',Decision(intent='plan'),[])
        self.assertEqual(result.status,'rejected')
        self.provider.propose.assert_not_called()

    def test_named_dish_must_include_new_food_in_quantified_ingredients(self):
        from food_agent.recipe_discovery import audit_requested_recipes
        from food_agent.domain import Meal,Dish,Portion
        dish=Dish(name='虾仁焖饭',role='主菜',prep_minutes=30,steps=['加入虾仁'],
                  portions=[Portion(member_id='x',ingredients={'rice':100})])
        meals=[Meal(day=1,meal_type='午餐',dishes=[dish])]
        hints=[{'requested_name':'虾仁焖饭','ingredients':[{'ingredient_id':'extra-shrimp'}]}]
        self.assertTrue(audit_requested_recipes(meals,hints))
        dish.portions[0].ingredients['extra-shrimp']=100
        self.assertEqual(audit_requested_recipes(meals,hints),[])

    def test_optional_unknown_selection_never_binds_but_known_requested_food_is_kept(self):
        from food_agent.chat_provider import DeepSeekChatProvider
        from food_agent.domain import IngredientSelection
        provider = DeepSeekChatProvider()
        provider.structured = Mock(return_value=IngredientSelection(ingredient_ids=['fish']))
        provider.requested_recipe_hints = [{'ingredients':[{'ingredient_id':'rice'},{'ingredient_id':'forbidden'}]}]
        chosen = provider.select_ingredients(PlanningContext(), {'rice':self.base}, [])
        self.assertEqual(set(chosen),{'rice'})
        self.assertIn('fish',provider.ingredient_selection_notes[0])
        payload=provider.structured.call_args.args[1]
        self.assertNotIn('source',payload['available_database_ingredients'][0])

    def test_named_dish_in_wrong_meal_does_not_satisfy_request(self):
        from food_agent.recipe_discovery import audit_requested_recipes
        from food_agent.domain import Meal,Dish,Portion
        dish=Dish(name='红烧肉',role='主菜',prep_minutes=30,steps=['烧熟'],
                  portions=[Portion(member_id='x',ingredients={'rice':100})])
        meal=Meal(day=1,meal_type='晚餐',dishes=[dish])
        hints=[{'requested_name':'红烧肉','requested_placements':[{'day':None,'meal_type':'午餐'}]}]
        self.assertTrue(audit_requested_recipes([meal],hints))
        meal.meal_type='午餐'
        self.assertEqual(audit_requested_recipes([meal],hints),[])

    def test_saved_optional_identity_is_not_mandatory_in_adapted_recipe(self):
        from food_agent.recipe_discovery import audit_requested_recipes
        from food_agent.domain import Meal,Dish,Portion
        dish=Dish(name='黄河大鲤鱼',role='主菜',prep_minutes=30,steps=['鱼充分烧熟'],
                  portions=[Portion(member_id='x',ingredients={'carp':150})])
        hints=[{'requested_name':'黄河大鲤鱼','required_ingredient_ids':[],
                'ingredients':[{'ingredient_id':'carp'},{'ingredient_id':'extra-old-garnish'}]}]
        self.assertEqual(audit_requested_recipes([Meal(day=1,meal_type='午餐',dishes=[dish])],hints),[])


if __name__ == '__main__':
    unittest.main()
