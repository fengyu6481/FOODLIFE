"""Run as server administrator after deployment; isolated account is removed."""
import secrets
import sqlite3
import subprocess
import time
import httpx

base = 'https://123.57.40.246'
name = 'deploy_' + secrets.token_hex(6)
password = secrets.token_urlsafe(24)
def check(response):
    assert response.status_code == 200, (response.request.url.path, response.status_code)
    return response.json()

try:
    with httpx.Client(base_url=base, timeout=30, trust_env=False, headers={'Origin':base}) as client:
        check(client.post('/api/auth/register', json={'username':name, 'password':password}))
        assert check(client.get('/api/me'))['guest'] is False
        profile = check(client.get('/api/profile'))
        profile['nickname'] = 'deployment persistence check'
        check(client.patch('/api/profile', json=profile))
        check(client.post('/api/logout'))
        assert client.get('/api/me').status_code == 401
        check(client.post('/api/auth/login', json={'username':name, 'password':password}))
        assert check(client.get('/api/profile'))['nickname'] == profile['nickname']
        # A reloaded profile must remain valid input for the next edit.
        check(client.patch('/api/profile', json=check(client.get('/api/profile'))))
        subprocess.run(['systemctl', 'restart', 'food-agent-web'], check=True)
        for _ in range(30):
            try:
                if client.get('/api/health').status_code == 200:
                    break
            except httpx.TransportError:
                pass
            time.sleep(1)
        assert check(client.get('/api/me'))['username'] == name
        assert check(client.get('/api/profile'))['nickname'] == profile['nickname']
        print('PASS: HTTPS registration, logout, login, profile persistence and session recovery after service restart')
finally:
    with sqlite3.connect('/var/lib/food-agent-web/web.sqlite3') as db:
        row = db.execute('SELECT id FROM web_users WHERE username=?', (name,)).fetchone()
        if row:
            db.execute('DELETE FROM web_entries WHERE owner=?', (row[0],))
            db.execute('DELETE FROM web_sessions WHERE owner=?', (row[0],))
            db.execute('DELETE FROM web_users WHERE id=?', (row[0],))
