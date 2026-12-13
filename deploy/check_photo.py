"""Real-model acceptance using one disposable guest, never an existing account."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import date
import json
from pathlib import Path
import time
from uuid import uuid4

import httpx


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--base',default='http://127.0.0.1:8012');parser.add_argument('--image',required=True);parser.add_argument('--output',required=True)
    args=parser.parse_args();report={};base=args.base.rstrip('/')
    with httpx.Client(base_url=base,timeout=120,headers={'Origin':base}) as client:
        def ok(response,status=200):
            if response.status_code!=status:raise AssertionError(f'HTTP {response.status_code}: {response.text[:300]}')
            return response.json()
        health=ok(client.get('/api/health'));assert health['vision_configured'] and health['model_configured']
        ok(client.post('/api/auth/guest'))
        initial=ok(client.get('/api/plans/history'))
        job=ok(client.post('/api/plans',json={'text':'一天一人三餐，预算100元，常见家常菜，直接生成，不要追问。',
            'settings':{'people':1,'days':1,'budget':100},'offline':False}),202)['job_id']
        path=Path(args.image)
        def image_request():
            return client.post('/api/food-images/analyze',files={'file':(path.name,path.read_bytes(),'image/png')})
        with ThreadPoolExecutor(max_workers=1) as executor:
            future=executor.submit(image_request);overlap=False;started=time.monotonic()
            while not future.done():
                state=ok(client.get('/api/jobs/'+job))
                if state['status']=='running':overlap=True
                time.sleep(.5)
            analyzed=ok(future.result());report['image_seconds']=round(time.monotonic()-started,2)
        report.update(overlap_seen=overlap,image_id=analyzed['id'],foods=[r['name'] for r in analyzed['foods']],nutrition=analyzed['nutrition'])
        assert overlap,'No verified overlapping live requests'
        assert analyzed['foods'] and analyzed['nutrition']['kcal'] is not None
        report['initial_image_prediction']=analyzed
        for _ in range(360):
            state=ok(client.get('/api/jobs/'+job))
            if state['status'] in ('completed','failed'):break
            time.sleep(.5)
        assert state['status']=='completed',state
        after=ok(client.get('/api/plans/history'))
        assert after['revisions'] and after['current_revision_id']
        assert after.get('image_candidates',[])==initial.get('image_candidates',[])
        report['planner']={'status':state['status'],'revision_id':after['current_revision_id'],'meal_count':len(after['revisions'][-1]['meals'])}
        body={'title':'识图专项验收','date':date.today().isoformat(),'meal_type':'午餐','image_estimate_id':analyzed['id'],'request_id':uuid4().hex}
        saved=ok(client.post('/api/food-logs',json=body));duplicate=ok(client.post('/api/food-logs',json=body));assert saved['id']==duplicate['id']
        half=ok(client.post('/api/food-images/'+analyzed['id']+'/refine',json={'consumed_fraction':.5}))
        assert abs(half['nutrition']['kcal']-analyzed['nutrition']['kcal']/2)<.1
        corrected=ok(client.post('/api/food-images/'+half['id']+'/refine',json={'note':'保持食物种类和份量不变，按少油做法重新估算。','consumed_fraction':.5}))
        assert corrected['foods']
        logs=ok(client.get('/api/food-logs'));assert len(logs)==1 and logs[0]['nutrition']==saved['nutrition']
        weekly=ok(client.get('/api/analytics/weekly'))['days'][-1];assert weekly['count']==1 and weekly['kcal']==round(saved['nutrition']['kcal'],1)
        assert ok(client.get('/api/plans/history'))==after
        with httpx.Client(base_url=base,timeout=30,headers={'Origin':base}) as other:
            assert other.post('/api/auth/guest').status_code==200
            assert other.post('/api/food-images/'+analyzed['id']+'/refine',json={'consumed_fraction':.5}).status_code==404
        assert client.post('/api/food-images/analyze',files={'file':('bad.png',b'not-image','image/png')}).status_code==422
        report.update(photo_log_id=saved['id'],idempotent=True,half_nutrition=half['nutrition'],correction_nutrition=corrected['nutrition'],snapshot_stable=True,owner_isolation=True,weekly=weekly,status='passed')
    Path(args.output).write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({k:v for k,v in report.items() if k!='initial_image_prediction'},ensure_ascii=False,indent=2))

if __name__=='__main__':main()
