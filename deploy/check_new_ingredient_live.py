import os,sys,json,tempfile
from pathlib import Path
from dotenv import dotenv_values
os.environ.update({k:v for k,v in dotenv_values('/etc/food-agent.env').items() if v is not None})
sys.path.insert(0,'/opt/food-agent/releases/20261102-search-food-flex-v1')
from food_agent.chat_provider import DeepSeekChatProvider
from food_agent.domain import PlanningContext
from food_agent.knowledge import EvidenceProvider,SearchProvider,IngredientRepository
from food_agent.storage import Store
from food_agent.recipe_discovery import discover
from food_agent.food_enrichment import enrich
from food_agent.plan_tools import allowed_pool
with tempfile.TemporaryDirectory() as td:
    store=Store(Path(td)/'isolated.sqlite3'); repo=IngredientRepository(store)
    provider=DeepSeekChatProvider(); ep=EvidenceProvider(store,SearchProvider())
    assert not any('宝塔花菜' in (i.name or '') for i in repo.all())
    hints,evidence,notes=discover(provider,ep,repo,PlanningContext(),'我想吃宝塔花菜，库存里没有，可以采购，做一道简单的家常菜')
    print(json.dumps({'stage':'discovered','names':[h['name'] for h in hints],'new_foods':[i.name for i in repo.overrides.values()]},ensure_ascii=False),flush=True)
    print(json.dumps(hints,ensure_ascii=False),flush=True)
    used={i['ingredient_id'] for h in hints for i in h['ingredients']}
    pool=allowed_pool(PlanningContext(),repo)
    assert used<=pool.keys(),used-pool.keys()
    selected={k:pool[k] for k in used}
    updated,records,data_notes=enrich(provider,ep,repo,selected,evidence)
    added=[i for i in updated.values() if '宝塔' in (i.name or '')]
    assert added and all(i.price is not None and all(n is not None for n in i.nutrition) for i in added)
    report={'dish':hints[0]['name'],'ingredient':added[0].name,'price_estimate':added[0].price,'nutrition_estimate':added[0].nutrition,'estimated':added[0].status,'web_sources':len([e for e in records if e.kind=='web']),'production_data_written':False}
    Path('/opt/food-agent/releases/20261102-search-food-flex-v1/deploy/search-food-new-ingredient.json').write_text(json.dumps(report,ensure_ascii=False,indent=2))
    print(json.dumps(report,ensure_ascii=False),flush=True)

