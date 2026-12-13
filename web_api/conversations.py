"""Owner-scoped planning conversations and one-time legacy migration."""
from datetime import datetime, timezone
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import select

from food_agent.domain import PlanningContext, Member
from .database import Entry
from .models import Profile


def stamp():
    return datetime.now(timezone.utc).isoformat()


def initial_context(db, owner):
    row = db.get(Entry, owner + ':profile')
    profile = Profile.model_validate(row.data) if row else Profile()
    return PlanningContext(settings=profile.settings, selected_member_ids=[], members=[
        Member(id=f"guest-{i}", name=f"用餐者{i}（未建档）") for i in range(1, profile.settings.people + 1)])


def ensure_conversations(factory, owner):
    with factory() as db:
        index = db.get(Entry, owner + ':conversations')
        if index:
            return index.data['active_id']
    # A deterministic migration ID and a write transaction make this idempotent.
    with factory.begin() as db:
        if db.bind.dialect.name == 'sqlite':
            db.connection().exec_driver_sql('BEGIN IMMEDIATE')
        index = db.get(Entry, owner + ':conversations')
        if index:
            return index.data['active_id']
        old = db.get(Entry, owner + ':context')
        ctx = PlanningContext.model_validate(old.data) if old else initial_context(db, owner)
        ctx.assistant_messages = []
        cid = owner + ':conversation:initial'
        timestamp = stamp()
        db.add(Entry(id=cid, owner=owner, kind='conversation', data={
            'title': '之前的膳食对话' if ctx.messages or ctx.revisions else '新膳食对话',
            'updated_at': timestamp, 'context': ctx.model_dump(mode='json')}))
        db.add(Entry(id=owner + ':conversations', owner=owner, kind='conversation_index', data={'active_id': cid}))
        if old:
            db.delete(old)
        # Legacy jobs can contain side-assistant replies. They are not history.
        for row in db.scalars(select(Entry).where(Entry.owner == owner, Entry.kind == 'job')):
            if row.data.get('status') in ('completed', 'failed'):
                db.delete(row)
        return cid


def conversation_row(db, owner, cid):
    row = db.get(Entry, cid)
    if not row or row.owner != owner or row.kind != 'conversation':
        raise HTTPException(404, '对话不存在')
    return row


def summary(row):
    ctx = row.data['context']
    return {'id': row.id, 'title': row.data['title'], 'updated_at': row.data['updated_at'],
            'preview': ctx['messages'][-1]['content'][:80] if ctx['messages'] else ''}


class ContextStore:
    def __init__(self, db, owner, conversation_id=None):
        self.db, self.owner = db, owner
        self.cid = conversation_id or ensure_conversations(db, owner)
        self.lease = None
        self.saved = None

    def load(self, token):
        with self.db() as db:
            return PlanningContext.model_validate(conversation_row(db, self.owner, self.cid).data['context'])

    def begin(self, token, request_id):
        self.lease = uuid4().hex
        return self.lease, None

    def finish(self, token, request_id, lease, context, result):
        if lease != self.lease:
            raise ValueError('请求已失效')
        context.assistant_messages = []
        with self.db.begin() as db:
            row = conversation_row(db, self.owner, self.cid)
            title = row.data['title']
            if title == '新膳食对话' and context.messages:
                title = context.messages[0].content[:24]
            row.data = {'title': title, 'updated_at': stamp(), 'context': context.model_dump(mode='json')}
        self.saved = result

    def release(self, *args):
        pass


class VolatileContextStore:
    """Side-assistant turns never write conversation data to disk."""
    def __init__(self, context):
        self.context = context

    def load(self, token):
        return self.context.model_copy(deep=True)

    def begin(self, *args):
        return 'volatile', None

    def finish(self, token, request_id, lease, context, result):
        self.context = context

    def release(self, *args):
        pass
