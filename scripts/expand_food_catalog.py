"""Generate resumable, explicitly estimated national reference foods and recipes.

No production writes. Uses existing SSHTransport to keep the API key remote.
Rebuild formal data afterwards with integrate_food_data.py and import_data.py.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
from datetime import datetime, timezone

import httpx
from pydantic import BaseModel, ConfigDict, Field

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from check_food_runtime import SSHTransport
from food_agent.recipe_discovery import FoodIdentity, DiscoveredRecipe, validate_recipe
from food_agent.food_enrichment import Supplement
from food_agent.food_enrichment import Supplements
from food_agent.catalog_expansion import reference_food
from food_agent.ingredients import Ingredient, LocalIngredientRepository


class ReferenceFood(BaseModel):
    model_config = ConfigDict(extra='forbid')
    identity: FoodIdentity
    values: Supplement


class FoodBatch(BaseModel):
    items: list[ReferenceFood] = Field(min_length=1, max_length=25)


class RecipeBatch(BaseModel):
    items: list[DiscoveredRecipe] = Field(min_length=1, max_length=20)


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False), encoding='utf-8')
    temp.replace(path)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--ssh-host', required=True)
    p.add_argument('--foods', type=int, default=500)
    p.add_argument('--recipes', type=int, default=500)
    p.add_argument('--food-topic', help='Prioritize a specific missing ordinary food identity')
    args = p.parse_args()
    os.environ['FOOD_AGENT_CATALOG_MODE'] = 'formal'
    from openai import OpenAI
    from food_agent.chat_provider import DeepSeekChatProvider
    from food_agent.knowledge import EvidenceProvider, SearchProvider
    from food_agent.storage import Store
    out = ROOT/'data/expansion/reference.json'
    output = ROOT/'validation/catalog-expansion'/datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')
    output.mkdir(parents=True, exist_ok=True)
    extension = json.loads(out.read_text(encoding='utf-8')) if out.exists() else {'ingredients': [], 'prices': [], 'recipes': [], 'evidence': []}
    base = json.loads((ROOT/'data/source/bundle.json').read_text(encoding='utf-8'))
    foods = {i.id: i for i in LocalIngredientRepository().all()}
    for r in extension['ingredients']:
        foods[r['id']] = Ingredient(r['id'], r['group'], None, 'kg' if r['unit']=='g' else 'L',
            tuple(r.get(k) for k in ('kcal','protein_g','carbs_g','fat_g')), tuple(r['allergens']),
            name=r['name'], category=r['category'], status='estimated')
    transport = SSHTransport(args.ssh_host, output)
    client = httpx.Client(transport=transport)
    provider = DeepSeekChatProvider(client=OpenAI(api_key='remote-memory-only', base_url='https://api.deepseek.com', http_client=client, max_retries=0))
    search = SearchProvider(api_key='remote-memory-only', client=client)
    with tempfile.TemporaryDirectory(prefix='food-expansion-') as folder:
        ep = EvidenceProvider(Store(Path(folder)/'cache.sqlite3'), search)
        topics = ['常见谷物杂粮面食早餐', '常见蔬菜菌菇豆制品', '常见水果坚果种子',
                  '常见肉禽内脏分割部位', '常见鱼虾贝净肉可食部', '常见调味酱料香辛料',
                  '常见蛋奶饮品烘焙原料', '常见地方蔬菜干货']
        if args.food_topic:
            topics.insert(0,args.food_topic)
        for batch in range(30):
            if len(foods) >= args.foods:
                break
            topic = topics[batch % len(topics)]
            found = ep.retrieve(topic+' 每100克 营养 价格', explicit_web=True, health=False)
            web = [e.model_copy(update={'passage': e.passage[:1600], 'full_text': False}) for e in found if e.kind=='web'][:3]
            count = min(20, args.foods-len(foods))
            result = provider.structured('catalog_foods', {'topic': topic, 'count': count,
                'existing_names': [i.name or i.id for i in foods.values()],
                'evidence': [e.model_dump() for e in web]}, FoodBatch)
            urls = {e.url for e in web}
            added = 0
            for item in result.items:
                if any(item.identity.name in {i.name, *i.aliases} for i in foods.values()):
                    continue
                if set(item.values.source_urls)-urls:
                    continue
                try:
                    row, price = reference_food(item.identity, item.values, 'food-reference-v2', item.values.source_urls)
                except ValueError:
                    continue
                if row['id'] in foods:
                    continue
                row['source_date'] = datetime.now(timezone.utc).date().isoformat()
                extension['ingredients'].append(row)
                if price:
                    extension['prices'].append(price)
                extension['evidence'].append({'dataset': 'ingredients', 'record_id': row['id'],
                    'status': 'estimated', 'model': provider.model, 'method': item.values.basis,
                    'identity_basis': item.identity.identity_basis, 'source_urls': item.values.source_urls,
                    'retrieved_evidence': [e.model_dump() for e in web]})
                foods[row['id']] = Ingredient(row['id'], row['group'], item.values.price,
                    'kg' if row['unit']=='g' else 'L', (item.values.kcal,item.values.protein,item.values.carbs,item.values.fat),
                    tuple(row['allergens']), name=row['name'], category=row['category'], status='estimated')
                added += 1
            save(out, extension)
            print('FOODS',len(foods),'added',added,flush=True)
        recipe_names = {r['name'] for r in [*base['recipes'], *extension['recipes']]}
        extension.setdefault('supplements', [])
        completed = {r['ingredient_id'] for r in extension['supplements']}
        missing = [i for i in LocalIngredientRepository().all() if i.planning_ready
            and (i.price is None or i.sodium_mg is None or any(v is None for v in i.nutrition))]
        for start in range(0,len(missing),15):
            batch = missing[start:start+15]
            result = provider.structured('food_enrichment', {'foods':[{'id':i.id,'name':i.name,'amount_unit':i.amount_unit,
                'price_unit':i.unit,'nutrition':dict(zip(('kcal','protein','carbs','fat'),i.nutrition)),
                'sodium_mg':i.sodium_mg,'price':i.price,
                'missing_fields':[k for k,v in zip(('kcal','protein','carbs','fat','sodium_mg','price'),(*i.nutrition,i.sodium_mg,i.price)) if v is None]}
                for i in batch], 'evidence':[],
                'policy':'扩充全国参考库；对未知字段给合理经验估算，basis明确模型参考估算；source_urls必须为空，已有值不修改。必须将选定估值实际写入对应JSON字段，不得仅在basis里写数值而字段仍为null。普通食品价格按可食部而非带骨带壳购买重量；不能确定可食率时给净肉商品粗估并说明。'}, Supplements)
            allowed = {i.id for i in batch}
            for item in result.items:
                if item.ingredient_id in allowed and not item.source_urls:
                    previous = next((r for r in extension['supplements'] if r['ingredient_id']==item.ingredient_id),None)
                    if previous:
                        for k,v in item.model_dump().items():
                            if k in ('basis','source_urls') or previous.get(k) is None:
                                previous[k] = v
                    else:
                        extension['supplements'].append(item.model_dump())
                    completed.add(item.ingredient_id)
            save(out,extension)
            print('SUPPLEMENTS',len(completed),flush=True)
        topics = ['北方家常炒菜炖菜', '南方清蒸炖煮家常菜', '早餐面点粥面', '素食豆腐菌菇蔬菜',
                  '鱼虾贝家常菜', '家常汤羹', '儿童家庭清淡共餐', '川湘家常菜',
                  '地方特色主食和面食', '肉禽家常菜', '快手便当', '全谷杂粮家常菜']
        available = {k:i for k,i in foods.items() if i.planning_ready}
        for batch in range(45):
            if len(recipe_names) >= args.recipes:
                break
            topic = topics[batch % len(topics)]
            found = ep.retrieve(topic+' 做法 配料 克', explicit_web=True, health=False)
            web = [e.model_copy(update={'passage': e.passage[:1800], 'full_text': False}) for e in found if e.kind=='web'][:3]
            result = provider.structured('catalog_recipes', {'topic':topic, 'count':min(15,args.recipes-len(recipe_names)),
                'existing_names':sorted(recipe_names), 'foods':[{'id':i.id,'name':i.name or i.id,'unit':i.amount_unit} for i in available.values()],
                'evidence':[e.model_dump() for e in web]}, RecipeBatch)
            added=0
            for recipe in result.items:
                if recipe.name in recipe_names or recipe.new_foods:
                    continue
                try:
                    validate_recipe(recipe, available, web)
                except ValueError:
                    continue
                rid='reference-'+hashlib.sha256(recipe.name.encode()).hexdigest()[:16]
                row={**recipe.model_dump(exclude={'new_foods'}),'id':rid,'status':'estimated',
                    'source_url':recipe.source_urls[0] if recipe.source_urls else '',
                    'estimation_method':recipe.method,'source_review':'model_reference_recipe',
                    'planning_ready':True,'nutrition_ready':False,'cost_ready':False,
                    'standardization':'整份原料可食部，用水不计采购；家常参考配方，营养为程序估算'}
                extension['recipes'].append(row)
                extension['evidence'].append({'dataset':'recipes','record_id':rid,'status':'estimated',
                    'method':recipe.method,'model':provider.model,'source_urls':recipe.source_urls,
                    'retrieved_evidence':[e.model_dump() for e in web]})
                recipe_names.add(recipe.name)
                added+=1
            save(out,extension)
            print('RECIPES',len(recipe_names),'added',added,flush=True)
        if extension.get('generation'):
            extension.setdefault('previous_generations', []).append(extension['generation'])
        extension['generation']={'model':provider.model,'usage':provider.usage,'created_at':datetime.now(timezone.utc).isoformat(),
            'policy':'全国参考估算；生成配方非逐条原文复刻；不覆盖已有事实，不虚构来源'}
        save(out,extension)
        save(output/'report.json', {'foods':len(foods),'recipes':len(recipe_names),'usage':provider.usage})


if __name__=='__main__':
    main()
