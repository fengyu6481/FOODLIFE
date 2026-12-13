"""Consistent SQLite backup; keep fourteen daily copies outside releases."""
from datetime import datetime, timezone, timedelta
from pathlib import Path
import sqlite3

folder = Path('/var/lib/food-agent-web')
backups = folder / 'backups'
backups.mkdir(mode=0o700, exist_ok=True)
now = datetime.now(timezone.utc)
target = backups / (now.strftime('%Y%m%dT%H%M%SZ') + '.sqlite3')
with sqlite3.connect(folder / 'web.sqlite3') as source:
    with sqlite3.connect(target) as destination:
        source.backup(destination)
for old in backups.glob('*.sqlite3'):
    if old.stat().st_mtime < (now - timedelta(days=14)).timestamp():
        old.unlink()
print('Database backup completed')
