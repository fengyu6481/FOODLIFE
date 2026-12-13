"""SQLite persistence, 7-day expiry, session isolation and idempotent turn leases."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import time
from contextlib import contextmanager

from .domain import PlanningContext, TurnResult


def data_dir() -> Path:
    path = Path(os.getenv("FOOD_AGENT_DATA_DIR", str(Path.home() / ".food-agent")))
    path.mkdir(parents=True, exist_ok=True)
    return path


class SessionBusy(RuntimeError):
    pass


class Store:
    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path else data_dir() / "food-agent.sqlite3"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS sessions (
                  token_hash TEXT PRIMARY KEY, context TEXT NOT NULL,
                  expires REAL NOT NULL, lease TEXT, busy_until REAL NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS turns (
                  token_hash TEXT NOT NULL, request_id TEXT NOT NULL, result TEXT NOT NULL,
                  PRIMARY KEY(token_hash, request_id));
                CREATE TABLE IF NOT EXISTS ingredients (id TEXT PRIMARY KEY, record TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS documents (id TEXT PRIMARY KEY, record TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS web_cache (key TEXT PRIMARY KEY, record TEXT NOT NULL, expires REAL NOT NULL);
            """)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(str(self.path), timeout=15)
        try:
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def new_token() -> str:
        return secrets.token_hex(32)

    @staticmethod
    def key(token: str) -> str:
        if not re.fullmatch(r"[a-f0-9]{64}", token):
            raise ValueError("无效会话标识")
        return hashlib.sha256(token.encode()).hexdigest()

    def load(self, token: str) -> PlanningContext:
        key = self.key(token)
        with self.connect() as db:
            expired = [r[0] for r in db.execute("SELECT token_hash FROM sessions WHERE expires < ?", (time.time(),))]
            db.executemany("DELETE FROM turns WHERE token_hash=?", [(k,) for k in expired])
            db.execute("DELETE FROM sessions WHERE expires < ?", (time.time(),))
            db.execute("DELETE FROM web_cache WHERE expires < ?", (time.time(),))
            row = db.execute("SELECT context FROM sessions WHERE token_hash=?", (key,)).fetchone()
            if row:
                return PlanningContext.model_validate_json(row[0])
            ctx = PlanningContext()
            db.execute("INSERT INTO sessions(token_hash,context,expires) VALUES(?,?,?)", (key, ctx.model_dump_json(), time.time()+7*86400))
            return ctx

    def begin(self, token: str, request_id: str):
        self.load(token)
        key, lease = self.key(token), secrets.token_hex(16)
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            previous = db.execute("SELECT result FROM turns WHERE token_hash=? AND request_id=?", (key, request_id)).fetchone()
            if previous:
                return None, TurnResult.model_validate_json(previous[0])
            changed = db.execute("UPDATE sessions SET lease=?,busy_until=? WHERE token_hash=? AND busy_until < ?", (lease, time.time()+600, key, time.time())).rowcount
            if not changed:
                raise SessionBusy("这段对话正在处理上一条请求，请稍后再试。")
        return lease, None

    def finish(self, token, request_id, lease, context, result):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            changed = db.execute("UPDATE sessions SET context=?,expires=?,lease=NULL,busy_until=0 WHERE token_hash=? AND lease=?", (context.model_dump_json(), time.time()+7*86400, self.key(token), lease)).rowcount
            if not changed:
                raise SessionBusy("请求已过期，原方案未覆盖，请重新发送。")
            db.execute("INSERT INTO turns VALUES(?,?,?)", (self.key(token), request_id, result.model_dump_json()))

    def release(self, token, lease):
        with self.connect() as db:
            db.execute("UPDATE sessions SET lease=NULL,busy_until=0 WHERE token_hash=? AND lease=?", (self.key(token), lease))

    def clear(self, token):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT busy_until FROM sessions WHERE token_hash=?", (self.key(token),)).fetchone()
            if row and row[0] > time.time():
                raise SessionBusy("处理中的请求结束后才能清除历史。")
            db.execute("DELETE FROM turns WHERE token_hash=?", (self.key(token),))
            db.execute("DELETE FROM sessions WHERE token_hash=?", (self.key(token),))

    def records(self, table):
        if table not in ("ingredients", "documents"):
            raise ValueError("unsupported table")
        with self.connect() as db:
            return [json.loads(r[0]) for r in db.execute(f"SELECT record FROM {table} ORDER BY id")]

    def upsert(self, table, records):
        if table not in ("ingredients", "documents"):
            raise ValueError("unsupported table")
        with self.connect() as db:
            db.executemany(f"INSERT OR REPLACE INTO {table} VALUES(?,?)", [(r["id"], json.dumps(r, ensure_ascii=False)) for r in records])

    def cached(self, key):
        with self.connect() as db:
            row = db.execute("SELECT record FROM web_cache WHERE key=? AND expires>?", (key, time.time())).fetchone()
            return json.loads(row[0]) if row else None

    def cache(self, key, record):
        with self.connect() as db:
            db.execute("INSERT OR REPLACE INTO web_cache VALUES(?,?,?)", (key, json.dumps(record, ensure_ascii=False), time.time()+86400))
