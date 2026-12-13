"""Release an already-tested photo build; preserve private SQLite data."""
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import time
import urllib.request

ROOT=Path('/opt/food-agent')
CURRENT=ROOT/'web-current'
TARGET=ROOT/'releases/20261028-photo-v1'
DATA=Path('/var/lib/food-agent-web')

def call(*args):subprocess.run(args,check=True,capture_output=True)

def healthy():
    with urllib.request.urlopen('http://127.0.0.1:8001/api/health',timeout=5) as r:
        data=json.load(r)
    assert data['status']=='ok' and data['vision_configured'] and data['model_configured']
    return data

def main():
    previous=CURRENT.resolve()
    assert previous!=TARGET and TARGET.is_dir()
    with sqlite3.connect(DATA/'web.sqlite3') as db:
        jobs=db.execute('SELECT data FROM web_entries WHERE kind=?',('job',)).fetchall()
    assert not any(json.loads(r[0]).get('status') in ('queued','running') for r in jobs),'Active planning jobs; release not changed'
    backup=DATA/'backups/releases'/datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ-photo')
    backup.mkdir(parents=True,mode=0o700)
    (backup/'previous-release.txt').write_text(str(previous)+'\n')
    shutil.copy2('/etc/food-agent.env',backup/'food-agent.env')
    call('systemctl','stop','food-agent-web')
    try:
        for source in DATA.glob('*.sqlite3'):
            with sqlite3.connect(source) as db,sqlite3.connect(backup/source.name) as out:db.backup(out)
        temporary=ROOT/'web-current.photo-next'
        assert not temporary.exists() and not temporary.is_symlink()
        temporary.symlink_to(TARGET);temporary.replace(CURRENT)
        call('systemctl','start','food-agent-web')
        for _ in range(30):
            try:health=healthy();break
            except Exception:time.sleep(.5)
        else:raise RuntimeError('New release health check failed')
    except Exception:
        temporary=ROOT/'web-current.photo-rollback'
        temporary.symlink_to(previous);temporary.replace(CURRENT)
        call('systemctl','restart','food-agent-web')
        raise
    print(json.dumps({'release':str(TARGET),'previous':str(previous),'backup':str(backup),'health':health},ensure_ascii=False))

if __name__=='__main__':main()
