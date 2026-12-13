from copy import deepcopy
import unittest

from food_agent.catalog_expansion import merge_expansion, reference_food
from food_agent.food_enrichment import Supplement
from food_agent.recipe_discovery import FoodIdentity


class ReferenceTests(unittest.TestCase):
    def identity(self):
        return FoodIdentity(name='抱子甘蓝',state='raw',category='蔬菜',unit='g',
            identity_basis='新鲜抱子甘蓝可食部，非普通卷心菜',ordinary_food=True,identity_certain=True)

    def test_reference_has_honest_estimate_and_preserves_missing_micronutrients(self):
        values=Supplement(ingredient_id='x',kcal=43,protein=3.4,carbs=9,fat=.3,sodium_mg=25,
                          price=30,basis='模型参考估算，全国普通零售，品牌地区有差异')
        row,price=reference_food(self.identity(),values,'v2',[])
        self.assertEqual(row['status'],'estimated')
        self.assertEqual(row['source_url'],'')
        self.assertIsNone(row['calcium_mg'])
        self.assertEqual(price['normalized_unit'],'kg')

    def test_merging_is_additive_idempotent_and_does_not_replace_fact_or_price(self):
        values=Supplement(ingredient_id='x',kcal=43,protein=3.4,carbs=9,fat=.3,sodium_mg=25,
                          price=30,basis='模型参考估算，全国零售')
        row,price=reference_food(self.identity(),values,'v2',[])
        old={**row,'kcal':99}
        ingredients={row['id']:old}
        prices=[{**price,'normalized_price':50}]
        extension={'ingredients':[row],'prices':[price],'recipes':[]}
        for _ in range(2): merge_expansion(ingredients,[],prices,[],extension)
        self.assertEqual(ingredients[row['id']]['kcal'],99)
        self.assertEqual(len(prices),1)
        self.assertEqual(prices[0]['normalized_price'],50)

    def test_supplements_preserve_true_zero_and_known_price(self):
        row={'id':'x','unit':'g','status':'verified','identity_reviewed':True,
             'kcal':100,'protein_g':0,'carbs_g':None,'fat_g':0,'sodium_mg':None}
        ingredients={'x':row}
        prices=[{'ingredient_id':'x','cost_ready':True,'normalized_price':20}]
        supplement=Supplement(ingredient_id='x',kcal=500,protein=5,carbs=25,fat=3,sodium_mg=5,
            price=10,basis='模型参考估算，仅补未知').model_dump()
        merge_expansion(ingredients,[],prices,[],{'supplements':[supplement]})
        self.assertEqual(ingredients['x']['kcal'],100)
        self.assertEqual(ingredients['x']['protein_g'],0)
        self.assertEqual(ingredients['x']['carbs_g'],25)
        self.assertEqual(prices[0]['normalized_price'],20)

    def test_ambiguous_pending_identity_is_not_promoted_by_numeric_estimates(self):
        row={'id':'x','unit':'g','status':'pending','identity_reviewed':False,'kcal':None}
        ingredients={'x':deepcopy(row)}
        supplement=Supplement(ingredient_id='x',kcal=50,price=10,basis='模型参考估算').model_dump()
        merge_expansion(ingredients,[],[],[],{'supplements':[supplement]})
        self.assertEqual(ingredients['x'],row)
