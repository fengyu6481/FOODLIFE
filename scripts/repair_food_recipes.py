"""Repair blocked contributor recipes as explicit model-adapted home recipes."""
import argparse
import json
import os
from pathlib import Path
import tempfile
import httpx

from expand_food_catalog import ROOT, RecipeBatch, save
from check_food_runtime import SSHTransport
from food_agent.recipe_discovery import validate_recipe
from food_agent.ingredients import LocalIngredientRepository


def restrict_sources(recipe, evidence):
    allowed={e.url for e in evidence if e.kind=='web'}
    rejected=[u for u in recipe.source_urls if u not in allowed]
    if rejected:
        recipe.source_urls=[u for u in recipe.source_urls if u in allowed]
        recipe.method=('模型经验修订配方；未取得的引用不采纳，不视为来源核验。'+recipe.method)[:1000]
    return rejected


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--ssh-host',required=True)
    parser.add_argument('--redo',nargs='*',default=[])
    args=parser.parse_args()
    os.environ['FOOD_AGENT_CATALOG_MODE']='formal'
    from openai import OpenAI
    from food_agent.chat_provider import DeepSeekChatProvider
    from food_agent.storage import Store
    from food_agent.knowledge import EvidenceProvider,SearchProvider
    path=ROOT/'data/expansion/reference.json'
    extension=json.loads(path.read_text(encoding='utf-8'))
    bundle=json.loads((ROOT/'data/source/bundle.json').read_text(encoding='utf-8'))
    extension.setdefault('recipe_patches',[])
    patched={r['id'] for r in extension['recipe_patches']}
    blocked=[r for r in bundle['recipes'] if (not r.get('planning_ready') and r['id'] not in patched) or r['name'] in args.redo]
    foods={i.id:i for i in LocalIngredientRepository().all() if i.planning_ready}
    out=ROOT/'validation/recipe-repair'
    out.mkdir(parents=True,exist_ok=True)
    client=httpx.Client(transport=SSHTransport(args.ssh_host,out))
    provider=DeepSeekChatProvider(client=OpenAI(api_key='remote-memory-only',base_url='https://api.deepseek.com',http_client=client,max_retries=0))
    with tempfile.TemporaryDirectory(prefix='recipe-repair-') as folder:
        ep=EvidenceProvider(Store(Path(folder)/'cache.sqlite3'),SearchProvider(api_key='remote-memory-only',client=client))
        for start in range(0,len(blocked),4):
            batch=blocked[start:start+4]
            found=[]
            for r in batch:
                rows=ep.retrieve(r['name']+' 做法 配料',explicit_web=True,health=False)
                found.extend(e.model_copy(update={'passage':e.passage[:1200],'full_text':False}) for e in rows if e.kind=='web')
            found=list({e.id:e for e in found}.values())
            result=provider.structured('recipe_repair',{'recipes_to_repair':batch,
                'foods':[{'id':i.id,'name':i.name or i.id,'unit':i.amount_unit} for i in foods.values()],
                'evidence':[e.model_dump() for e in found]},RecipeBatch)
            original={r['name']:r for r in batch}
            for recipe in result.items:
                if recipe.name not in original or recipe.new_foods:
                    continue
                rejected = restrict_sources(recipe,found)
                try:
                    validate_recipe(recipe,foods,found)
                except ValueError as exc:
                    corrected = provider.structured('recipe_repair',{'recipes_to_repair':[original[recipe.name]],
                        'invalid_recipe':recipe.model_dump(),'validation_error':str(exc),
                        'foods':[{'id':i.id,'name':i.name or i.id,'unit':i.amount_unit} for i in foods.values()],
                        'evidence':[e.model_dump() for e in found]},RecipeBatch)
                    recipe = next((r for r in corrected.items if r.name==recipe.name and not r.new_foods),None)
                    if recipe is None:
                        raise ValueError('菜谱修订模型未返回需要的同名配方')
                    rejected.extend(restrict_sources(recipe,found))
                    validate_recipe(recipe,foods,found)
                old=original[recipe.name]
                row={**recipe.model_dump(exclude={'new_foods'}),'id':old['id'],'status':'estimated',
                    'source_url':recipe.source_urls[0] if recipe.source_urls else '',
                    'estimation_method':recipe.method,'source_review':'model_adapted_reference',
                    'planning_ready':True,'nutrition_ready':False,'cost_ready':False,
                    'standardization':'明确修订的家常参考配方；生原料可食部g/ml；不声称原方复刻或逐项实测',
                    'review_issues':['原配方身份/单位问题已按本修订消除；营养及价格仍为已标记参考估算']}
                extension['recipe_patches']=[r for r in extension['recipe_patches'] if r['id']!=row['id']]
                extension['recipe_patches'].append(row)
                extension['evidence'].append({'dataset':'recipes','record_id':old['id'],
                    'model':provider.model,'status':'estimated','method':recipe.method,
                    'rejected_unverified_urls':rejected,
                    'retrieved_evidence':[e.model_dump() for e in found]})
            save(path,extension)
            print('REPAIRED',len(extension['recipe_patches']),flush=True)


if __name__=='__main__':
    main()
