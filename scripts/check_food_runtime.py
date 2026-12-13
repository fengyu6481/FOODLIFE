"""Opt-in real API acceptance with a local disposable user DB.

The SSH transport reads the existing server credential in memory. It writes no
server files, calls no production application endpoint and exports no secrets.
Run: python scripts/check_food_runtime.py --ssh-host aliyun --days 2
"""
import argparse
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import time

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

REMOTE = r'''
import json,pathlib,sys,urllib.request,urllib.error
p=json.load(sys.stdin)
if p['path'] not in ('/chat/completions','/v1/chat/completions','/v1/tools/search','/v1/tools/fetch'):
    raise SystemExit('unsupported route')
v={}
for line in pathlib.Path('/etc/food-agent.env').read_text().splitlines():
    if '=' in line and not line.lstrip().startswith('#'):
        k,x=line.split('=',1);v[k.strip()]=x.strip().strip('"').strip("'")
req=urllib.request.Request('https://api.deepseek.com'+p['path'],data=json.dumps(p['body']).encode(),
    headers={'Authorization':'Bearer '+v['DEEPSEEK_API_KEY'],'Content-Type':'application/json'})
try:
    with urllib.request.urlopen(req,timeout=p['timeout']) as r:
        print(json.dumps({'status':r.status,'body':json.load(r)}))
except urllib.error.HTTPError as e:
    print(json.dumps({'status':e.code,'body':{'error':{'message':'Remote API HTTP error'}}}))
except Exception:
    print(json.dumps({'status':502,'body':{'error':{'message':'Remote API connection failed'}}}))
'''


class SSHTransport(httpx.BaseTransport):
    def __init__(self, host, output):
        self.host, self.output, self.events = host, output, []

    def handle_request(self, request):
        start = time.monotonic()
        route = request.url.path
        payload = {'path': route, 'body': json.loads(request.content),
                   'timeout': 120 if 'completions' in route else 20}
        print('API', route, payload['body'].get('query', ''), flush=True)
        result = subprocess.run(['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10', self.host,
            'python3 -c '+shlex.quote(REMOTE)], input=json.dumps(payload).encode(),
            capture_output=True, timeout=payload['timeout']+20)
        if result.returncode:
            raise RuntimeError('SSH API transport failed (no credentials exported)')
        response = json.loads(result.stdout)
        self.events.append({'path': route, 'query': payload['body'].get('query'),
            'seconds': round(time.monotonic()-start, 2), 'status': response['status']})
        self.output.joinpath('api-events.json').write_text(json.dumps(self.events, ensure_ascii=False, indent=2), encoding='utf-8')
        return httpx.Response(response['status'], json=response['body'], request=request)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--ssh-host', required=True)
    parser.add_argument('--days', type=int, default=2, choices=(1, 2, 3))
    parser.add_argument('--output', type=Path, default=ROOT/'validation'/'food-runtime')
    parser.add_argument('--request', help='Explicit food request for discovery acceptance')
    parser.add_argument('--calorie-target', type=float)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    os.environ['FOOD_AGENT_CATALOG_MODE'] = 'formal'
    from openai import OpenAI
    from food_agent.chat_provider import DeepSeekChatProvider
    from food_agent.conversation import ConversationService
    from food_agent.domain import Decision, Message, PlanningContext, Settings
    from food_agent.knowledge import EvidenceProvider, SearchProvider
    from food_agent.storage import Store

    transport = SSHTransport(args.ssh_host, args.output)
    client = httpx.Client(transport=transport)
    search = SearchProvider(api_key='remote-memory-only', client=client)
    rows = search.search('"鸡胸肉" 食品 价格 每公斤', timeout=25)
    if not rows:
        raise RuntimeError('Real search returned no results')
    page = search.fetch(rows[0]['url'], timeout=25)
    summary = {'search_count': len(rows), 'search_first_url': rows[0]['url'],
        'fetch_fields': list(page), 'fetch_content_chars': len(page.get('content', ''))}
    args.output.joinpath('search-fetch.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf-8')
    print('Search/fetch verified', summary, flush=True)
    with tempfile.TemporaryDirectory(prefix='food-runtime-') as folder:
        store = Store(Path(folder)/'users.sqlite3')
        evidence = EvidenceProvider(store, search)
        provider = DeepSeekChatProvider(client=OpenAI(api_key='remote-memory-only', base_url='https://api.deepseek.com',
            http_client=client, max_retries=0))
        original_propose = provider.propose
        original_structured = provider.structured
        structured_events = []
        def recorded_structured(name, payload, schema):
            result = original_structured(name, payload, schema)
            structured_events.append({'task':name,'response':result.model_dump(mode='json')})
            args.output.joinpath('structured.json').write_text(json.dumps(structured_events, ensure_ascii=False, indent=2),encoding='utf-8')
            return result
        provider.structured = recorded_structured
        attempts = []
        def recorded_propose(*a, **kw):
            proposal = original_propose(*a, **kw)
            attempts.append([m.model_dump(mode='json') for m in proposal] if isinstance(proposal, list) else proposal.model_dump(mode='json'))
            args.output.joinpath('proposals.json').write_text(json.dumps(attempts, ensure_ascii=False, indent=2), encoding='utf-8')
            return proposal
        provider.propose = recorded_propose
        service = ConversationService(store, provider, evidence)
        context = PlanningContext(settings=Settings(people=2, days=args.days, budget=300*args.days, calorie_target=args.calorie_target))
        context.messages.append(Message(role='user', content=args.request or f'为两位健康成年人生成{args.days}天家常菜单，每天三餐，食材菜品多样，份量合理，避免天天重复同几道菜。没有其他忌口。'))
        trace = []
        result = service._plan(context, context.messages[-1].content, Decision(intent='plan'), trace)
        revision = context.current()
        report = {'result': result.model_dump(mode='json'), 'trace': trace, 'model': provider.model,
                  'usage': provider.usage, 'server_application_writes': False}
        if revision:
            args.output.joinpath('plan.json').write_text(revision.model_dump_json(indent=2), encoding='utf-8')
            dishes = [d for m in revision.meals for d in m.dishes]
            ids = {k for d in dishes for p in d.portions for k in p.ingredients}
            report.update(meals=len(revision.meals), dishes=len(dishes), unique_dish_names=len({d.name for d in dishes}),
                ingredients=len(ids), total_cost=revision.audit.total_cost,
                estimated_foods=len(revision.context_snapshot['food_estimates']),
                web_evidence=sum(e.kind == 'web' for e in revision.evidence),
                all_core_nutrition_known=all(v is not None for days in revision.audit.member_daily.values() for values in days.values() for v in values),
                hard_errors=revision.audit.hard_errors)
            report['dish_names'] = [d.name for d in dishes]
            report['dynamic_ingredients'] = [row['name'] for row in revision.context_snapshot['food_estimates'] if row['id'].startswith('extra-')]
        args.output.joinpath('report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)
        if result.status != 'committed':
            raise SystemExit(1)


if __name__ == '__main__':
    main()
