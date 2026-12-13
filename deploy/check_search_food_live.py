import os,sys,json,sqlite3,tempfile,time
from pathlib import Path
from dotenv import dotenv_values
os.environ.update({k:v for k,v in dotenv_values('/etc/food-agent.env').items() if v is not None})
sys.path.insert(0,'/opt/food-agent/releases/20261102-search-food-flex-v1')
from food_agent.conversation import ConversationService
from food_agent.chat_provider import DeepSeekChatProvider
from food_agent.domain import PlanningContext,Decision,Message
from food_agent.knowledge import EvidenceProvider,SearchProvider
from food_agent.storage import Store
with sqlite3.connect('file:/var/lib/food-agent-web/web.sqlite3?mode=ro',uri=True) as db:
    rows=[json.loads(r[0]) for r in db.execute("select data from web_entries where kind='conversation'")]
contexts=[PlanningContext.model_validate(r['context']) for r in rows if any('recipe_discovery_unavailable:' in t and '来源' in t for t in r['context'].get('trace',[]))]
assert contexts,'Missing affected context'
c=max(contexts,key=lambda c:c.messages[-1].created_at)
old=c.current().model_copy(deep=True)
target=next(d for m in old.meals for d in m.dishes if d.name=='香煎鸡胸肉')
c.messages.append(Message(role='user',content='把香煎鸡胸肉换成黄河大鲤鱼'))
p=DeepSeekChatProvider(); original=p.structured
def logged(name,payload,schema):
    start=time.monotonic(); result=original(name,payload,schema)
    detail={'stage':name,'seconds':round(time.monotonic()-start,1)}
    if name=='recipe_discovery':detail.update(name=result.name,source_ids=result.source_evidence_ids,source_urls=result.source_urls,new_foods=[i.name for i in result.new_foods])
    print(json.dumps(detail,ensure_ascii=False),flush=True)
    return result
p.structured=logged
with tempfile.TemporaryDirectory() as td:
    store=Store(Path(td)/'isolated.sqlite3')
    service=ConversationService(store,p,EvidenceProvider(store,SearchProvider()))
    trace=[]; result=service._plan(c,c.messages[-1].content,Decision(intent='replace',target_dish_id=target.id),trace)
    summary={'status':result.status,'trace':trace,'production_data_written':False}
    if result.status=='committed':
        revision=c.current(); changed=[(a,b) for m,n in zip(old.meals,revision.meals) for a,b in zip(m.dishes,n.dishes) if a!=b]
        summary.update(changed_dishes=len(changed),new_dish=changed[0][1].name,hard_errors=revision.audit.hard_errors,total_cost=revision.audit.total_cost,shopping=len(revision.audit.shopping))
        assert len(changed)==1 and '黄河大鲤鱼' in changed[0][1].name
        assert not revision.audit.hard_errors
    else:summary['reply']=result.reply
    Path('/opt/food-agent/releases/20261102-search-food-flex-v1/deploy/search-food-live.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2))
    print(json.dumps(summary,ensure_ascii=False),flush=True)
    assert result.status=='committed',result.reply
