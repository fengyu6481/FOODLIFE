"""Public deployment smoke test. Uses isolated guests; never prints cookies."""
import argparse
from datetime import date
import re
import time
import httpx

parser = argparse.ArgumentParser()
parser.add_argument('--url', default='https://123.57.40.246')
parser.add_argument('--real-model', action='store_true')
args = parser.parse_args()
base = args.url.rstrip('/')

def ok(response, code=200):
    assert response.status_code == code, (response.request.url.path, response.status_code, response.text[:200])
    return response

with httpx.Client(base_url=base, timeout=30, trust_env=False) as a, httpx.Client(base_url=base, timeout=30, trust_env=False) as b:
    page = ok(a.get('/'))
    assert '人间食事' in page.text
    assets = re.findall(r'(?:src|href)="(/assets/[^"]+)"', page.text)
    assert assets
    for path in assets:
        response = ok(a.get(path))
        assert 'max-age=31536000' in response.headers.get('cache-control', '')
        if path.endswith('.css'):
            font = re.search(r'url\(([^)]+\.woff2)\)', response.text)
            assert font
            ok(a.get('/assets/'+font[1].strip('"\'').split('/')[-1]))
    for path in ('/images/family-table-photo.jpg', '/images/family-table-illustration.jpg'):
        assert ok(a.get(path)).headers['content-type'].startswith('image/jpeg')
    assert ok(a.get('/api/health')).json()['status'] == 'ok'
    ok(a.get('/api/me'), 401)
    for client in (a, b):
        response = ok(client.post('/api/auth/guest', headers={'Origin':base}))
        cookie = response.headers['set-cookie'].lower()
        assert 'secure' in cookie and 'httponly' in cookie and 'samesite=lax' in cookie
        ok(client.get('/api/me'))
    ok(a.put('/api/fitness', json={'goal':'维持','weight':66,'calories':2100,'protein':110,'training_days':[1,3]}, headers={'Origin':base}))
    assert ok(a.get('/api/fitness')).json()['calories'] == 2100
    assert ok(b.get('/api/fitness')).json()['calories'] == 2000
    ok(a.post('/api/auth/guest', headers={'Origin':'https://example.org'}), 403)
    catalog = ok(a.get('/api/ingredients')).json()
    item = {'ingredient_id':catalog[0]['id'], 'quantity':100}
    record = ok(a.post('/api/inventory', json=item)).json()['id']
    assert len(ok(a.get('/api/inventory')).json()) == 1
    assert ok(b.get('/api/inventory')).json() == []
    ok(b.delete('/api/inventory/'+record), 404)
    ok(a.delete('/api/inventory/'+record))
    ok(a.post('/api/food-logs', json={'title':'部署验收','date':date.today().isoformat(),'meal_type':'早餐','items':[item]}))
    assert len(ok(a.get('/api/food-logs')).json()) == 1
    assert ok(b.get('/api/food-logs')).json() == []
    job = ok(a.post('/api/plans', json={'text':'请为两人生成一天三餐，预算200元，不吃海鲜。','settings':{'people':2,'days':1,'budget':200,'allergies':['海鲜']},'offline':not args.real_model}), 202).json()['job_id']
    ok(b.get('/api/jobs/'+job), 404)
    deadline = time.monotonic()+260
    while time.monotonic() < deadline:
        result = ok(a.get('/api/jobs/'+job)).json()
        if result['status'] in ('completed','failed'):
            break
        time.sleep(2)
    assert result['status'] == 'completed', result
    history = ok(a.get('/api/plans/history')).json()
    assert history['revisions'], result
    current = next(r for r in history['revisions'] if r['id'] == history['current_revision_id'])
    assert len(current['meals']) == 3 and not current['audit']['hard_errors']
    assert not ok(b.get('/api/plans/history')).json()['revisions']
    ok(a.get('/api/export'))
    print('PASS: trusted HTTPS, assets/fonts/images, secure session, origin rejection, owner isolation, inventory, nutrition log, 3-meal plan audit and history export. Mode:', 'real-model' if args.real_model else 'offline')
