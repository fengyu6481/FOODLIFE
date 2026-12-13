"""Same-origin web API. Model output never bypasses the existing planner audit."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
import threading
import time
from uuid import uuid4

from fastapi import FastAPI, Depends, HTTPException, Request, Response, UploadFile, File
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import select, delete

from food_agent.conversation import ConversationService
from food_agent.domain import PlanningContext, Decision, Member
from food_agent.ingredients import LocalIngredientRepository
from food_agent.knowledge import IngredientRepository
from food_agent.food_database import FoodCatalog, demo_mode, NUTRIENTS
from food_agent.llm import LLMError
from food_agent.photo_nutrition import PhotoProvider, PhotoError, PhotoRefinement, PhotoPrediction, PhotoFood, calculate, prediction_from_snapshot
from food_agent.storage import Store, SessionBusy
from .database import make_database, Entry, User, Session
from .models import Credentials, Profile, PlanRequest, Estimate, FoodLog, Inventory, Fitness, JournalPlanRequest, PlannedFoodLog, Amount
from .conversations import ContextStore, VolatileContextStore, ensure_conversations, conversation_row, initial_context, summary, stamp


def create_app(database_url=None):
    app = FastAPI(title="人间食事 API", version="1.0.0")
    app.state.db = make_database(database_url)
    app.state.executor = ThreadPoolExecutor(max_workers=3)
    app.state.locks = {}
    app.state.guard = threading.Lock()
    app.state.rate = {}
    app.state.assistant_jobs = {}
    try:
        app.state.food_db = None if demo_mode() else FoodCatalog()
        app.state.catalog = {i.id: i for i in LocalIngredientRepository().all()}
    except ValueError as exc:
        raise RuntimeError("食品数据库必须先导入；生产服务不回退演示目录。") from exc

    def db_entries(owner, kind):
        with app.state.db() as db:
            rows = db.scalars(select(Entry).where(Entry.owner == owner, Entry.kind == kind).order_by(Entry.created.desc())).all()
            return [{"id": e.id, "created": e.created, **e.data} for e in rows]

    def save(owner, kind, data, key=None):
        key = key or uuid4().hex
        with app.state.db.begin() as db:
            existing = db.get(Entry, key)
            if existing and existing.owner != owner:
                raise HTTPException(404, "记录不存在")
            if existing:
                existing.data = data
            else:
                db.add(Entry(id=key, owner=owner, kind=kind, data=data))
        return key

    def limited(key, cap, seconds=60):
        with app.state.guard:
            now = time.time()
            if len(app.state.rate) > 10000:
                app.state.rate = {k: v for k, v in app.state.rate.items() if now-v[0] < 3600}
            start, count = app.state.rate.get(key, (now, 0))
            if now-start > seconds:
                start, count = now, 0
            if count >= cap:
                raise HTTPException(429, "操作过于频繁，请稍后重试")
            app.state.rate[key] = start, count+1

    def production_check(request):
        if os.getenv("FOOD_AGENT_WEB_PRODUCTION") == "1" and request.url.scheme != "https":
            raise HTTPException(403, "公网账号功能要求 HTTPS")

    @app.middleware("http")
    async def same_origin(request, call_next):
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            origin = request.headers.get("origin")
            if origin and origin.rstrip("/") != str(request.base_url).rstrip("/"):
                return Response('跨站请求被拒绝', status_code=403)
            if request.headers.get("sec-fetch-site") == "cross-site":
                return Response('跨站请求被拒绝', status_code=403)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["X-Frame-Options"] = "DENY"
        if request.url.path.startswith("/api"):
            response.headers["Cache-Control"] = "no-store"
        return response

    def identity(request: Request):
        token = request.cookies.get("food_session", "")
        with app.state.db() as db:
            s = db.get(Session, hashlib.sha256(token.encode()).hexdigest()) if token else None
            if not s or s.expires < time.time():
                raise HTTPException(401, "请进入游客模式或登录")
            return {"owner": s.owner, "guest": s.guest}

    def new_session(response, owner, guest, request):
        token = secrets.token_urlsafe(48)
        with app.state.db.begin() as db:
            db.execute(delete(Session).where(Session.expires < time.time()))
            db.add(Session(id=hashlib.sha256(token.encode()).hexdigest(), owner=owner, guest=guest,
                           expires=time.time()+(86400 if guest else 7*86400)))
        response.set_cookie("food_session", token, httponly=True, secure=request.url.scheme == "https", samesite="lax",
                            max_age=None if guest else 7*86400)

    @app.get("/api/health")
    def health():
        version = "demo-v1" if demo_mode() else app.state.food_db.manifest()["version"]
        return {"status": "ok", "model_configured": bool(os.getenv("DEEPSEEK_API_KEY")),
                "vision_configured": bool(os.getenv("DEEPSEEK_VISION_API_KEY", "").strip()),
                "nutrition_source": "本地演示估算" if demo_mode() else "规范食品库（来源数据与全国参考估值；未知项保留）",
                "food_data_version": version}

    @app.post("/api/auth/guest")
    def guest(request: Request, response: Response):
        limited("guest:"+request.client.host, 20)
        owner = "guest:"+uuid4().hex
        new_session(response, owner, True, request)
        return {"guest": True}

    def password_hash(value, salt):
        return hashlib.scrypt(value.encode(), salt=salt.encode(), n=16384, r=8, p=1).hex()

    @app.post("/api/auth/{action}")
    def auth(action: str, body: Credentials, request: Request, response: Response):
        production_check(request)
        limited("auth:"+request.client.host, 12, 300)
        name = body.username.lower()
        if action not in ("register", "login"):
            raise HTTPException(404)
        with app.state.db.begin() as db:
            user = db.scalar(select(User).where(User.username == name))
            if action == "register":
                if user:
                    raise HTTPException(409, "该用户名已注册")
                salt = secrets.token_hex(16)
                user = User(id=uuid4().hex, username=name, password=salt+":"+password_hash(body.password, salt))
                db.add(user)
            else:
                encoded = user.password if user else "dummy:"+"0"*128
                salt, expected = encoded.split(":")
                if not hmac.compare_digest(password_hash(body.password, salt), expected):
                    raise HTTPException(401, "用户名或密码错误")
            owner = user.id
        new_session(response, owner, False, request)
        return {"username": name, "guest": False}

    @app.post("/api/logout")
    def logout(request: Request, response: Response):
        with app.state.db.begin() as db:
            db.execute(delete(Session).where(Session.id == hashlib.sha256(request.cookies.get("food_session", "").encode()).hexdigest()))
        response.delete_cookie("food_session")
        return {"ok": True}

    @app.get("/api/me")
    def me(who=Depends(identity)):
        with app.state.db() as db:
            user = db.get(User, who["owner"])
        return {"guest": who["guest"], "username": user.username if user else "游客"}

    @app.get("/api/profile")
    def profile(who=Depends(identity)):
        rows = db_entries(who["owner"], "profile")
        return {k: v for k, v in rows[0].items() if k in Profile.model_fields} if rows else Profile().model_dump(mode="json")

    @app.patch("/api/profile")
    def update_profile(body: Profile, who=Depends(identity)):
        if len({m.id for m in body.members}) != len(body.members):
            raise HTTPException(422, "成员ID不能重复")
        save(who["owner"], "profile", body.model_dump(mode="json"), who["owner"]+":profile")
        return body

    @app.get("/api/ingredients")
    def ingredients():
        return ingredient_rows(app.state.catalog.values())

    def ingredient_rows(records):
        return [{"id": i.id, "canonical_id": i.id, "name": i.name or i.id, "group": i.group, "category": i.category,
                 "unit": i.amount_unit, "nutrition": i.nutrition, "sodium_mg": i.sodium_mg,
                 "allergens": list(i.allergens), "source": i.source, "status": i.status,
                 "nutrition_ready": i.nutrition_ready, "cost_ready": i.price is not None,
                 "planning_ready": i.planning_ready, "available": i.planning_ready, "data_version": i.data_version}
                for i in records]

    def owner_repository(owner):
        repository = IngredientRepository(Store())
        ensure_conversations(app.state.db, owner)
        context = ContextStore(app.state.db, owner).load('')
        history = {}
        revisions = [r for row in db_entries(owner, 'conversation') for r in PlanningContext.model_validate(row['context']).revisions]
        revisions += [r for row in db_entries(owner, 'journal_plan') for r in PlanningContext.model_validate(row['context']).revisions]
        for revision in revisions:
            repository.use_snapshot(revision)
            history.update({k:i for k,i in repository.overrides.items() if k.startswith('extra-')})
        repository.use_snapshot(context.current())
        for key,item in history.items():
            repository.overrides.setdefault(key,item)
        return repository

    @app.get('/api/plan-ingredients')
    def plan_ingredients(who=Depends(identity)):
        return ingredient_rows(owner_repository(who['owner']).all())

    @app.get("/api/recipes")
    def recipes():
        if not app.state.food_db:
            return []
        return [r for r in app.state.food_db.records("recipes") if r.get("planning_ready")]

    @app.get("/api/food-database/health")
    def food_database_health():
        if not app.state.food_db:
            return {"version": "demo-v1", "counts": {}}
        return app.state.food_db.manifest()

    def service(owner, conversation_id=None):
        # Metadata repository remains separate from user records.
        store = Store()
        svc = ConversationService(store=store)
        svc.store = ContextStore(app.state.db, owner, conversation_id)
        return svc

    def context_payload(owner, cid):
        ctx = ContextStore(app.state.db, owner, cid).load('')
        return {**ctx.model_dump(mode='json'), 'conversation_id': cid}

    @app.get('/api/conversations')
    def conversations(who=Depends(identity)):
        owner = who['owner']
        active_id = ensure_conversations(app.state.db, owner)
        with app.state.db() as db:
            rows = db.scalars(select(Entry).where(Entry.owner == owner, Entry.kind == 'conversation')).all()
            return {'active_id': active_id, 'conversations': sorted([summary(r) for r in rows], key=lambda r: r['updated_at'], reverse=True)}

    @app.post('/api/conversations')
    def new_conversation(who=Depends(identity)):
        owner = who['owner']
        ensure_conversations(app.state.db, owner)
        with app.state.guard:
            if owner_busy(owner):
                raise HTTPException(409, '上一项任务尚未结束')
            with app.state.db.begin() as db:
                cid = uuid4().hex
                ctx = initial_context(db, owner)
                db.add(Entry(id=cid, owner=owner, kind='conversation', data={'title': '新膳食对话', 'updated_at': stamp(), 'context': ctx.model_dump(mode='json')}))
                db.get(Entry, owner+':conversations').data = {'active_id': cid}
        return context_payload(owner, cid)

    @app.get('/api/conversations/{cid}')
    def conversation(cid: str, who=Depends(identity)):
        return context_payload(who['owner'], cid)

    @app.post('/api/conversations/{cid}/activate')
    def activate_conversation(cid: str, who=Depends(identity)):
        owner = who['owner']
        ensure_conversations(app.state.db, owner)
        with app.state.guard:
            if owner_busy(owner):
                raise HTTPException(409, '上一项任务尚未结束')
            with app.state.db.begin() as db:
                conversation_row(db, owner, cid)
                db.get(Entry, owner+':conversations').data = {'active_id': cid}
        return context_payload(owner, cid)

    @app.get('/api/plans/history')
    def history(who=Depends(identity)):
        owner = who['owner']
        cid = ensure_conversations(app.state.db, owner)
        payload = context_payload(owner, cid)
        payload['all_revisions'] = [{**r, 'conversation_id': row['id']} for row in db_entries(owner, 'conversation') for r in row['context']['revisions']]
        return payload

    def owner_busy(owner):
        return (any(j['status'] in ('queued', 'running') for j in db_entries(owner, 'job')) or
                any(j['owner'] == owner and j['data']['status'] in ('queued', 'running') for j in app.state.assistant_jobs.values()))

    def save_job(owner, body, job_id, data):
        if body.assistant:
            with app.state.guard:
                app.state.assistant_jobs[job_id] = {'owner': owner, 'expires': time.time()+600, 'data': data}
        else:
            save(owner, 'job', {**data, 'conversation_id': body.conversation_id}, job_id)

    def run_plan(job_id, owner, body):
        lock = app.state.locks[owner]
        try:
            save_job(owner, body, job_id, {"status": "running", "stage": "理解需求 → 检索 → 生成 → 核算 → 审核"})
            with lock:
                svc = service(owner, body.conversation_id)
                if body.assistant:
                    temporary = svc.store.load(owner)
                    temporary.messages = []
                    temporary.assistant_messages = body.assistant_history
                    svc.store = VolatileContextStore(temporary)
                if not os.getenv("DEEPSEEK_API_KEY") and not body.offline:
                    raise ValueError("未配置模型密钥；请明确选择离线基础演示。")
                if body.assistant and (body.command != "question" or body.offline):
                    raise ValueError("小助手只支持在线问答")
                if body.offline and body.command != "plan":
                    raise ValueError("离线演示只支持基础菜单生成")
                ctx = svc.store.load(owner)
                if body.assistant:
                    patch = {}
                elif not ctx.messages and not ctx.revisions:
                    patch = {**body.settings.model_dump(), **(body.settings_patch or {})}
                elif body.settings_patch is not None:
                    patch = body.settings_patch
                else:
                    # Legacy clients used to resend a stale full form every turn.
                    # Existing conversations belong to the saved context; new clients
                    # explicitly identify edits rather than overwriting with defaults.
                    patch = {}
                planning_members = None
                ids = body.selected_member_ids
                if not body.assistant and ids is not None:
                    p = db_entries(owner, "profile")
                    profile = Profile.model_validate({k: v for k, v in p[0].items() if k not in ("id", "created")}) if p else Profile()
                    members = {m.id: m for m in profile.members}
                    people = patch.get("people", ctx.settings.people)
                    if len(ids) != len(set(ids)) or set(ids) - members.keys():
                        raise ValueError("所选成员不存在或重复，请重新选择。")
                    if len(ids) > people:
                        raise ValueError("所选成员数不能超过用餐人数。")
                    if ids != ctx.selected_member_ids or people != ctx.settings.people or not ctx.messages and not ctx.revisions:
                        current_members = {m.id: m for m in ctx.members} if ids == ctx.selected_member_ids else {}
                        planning_members = [current_members.get(mid, members[mid]).model_copy(deep=True) for mid in ids]
                        planning_members += [Member(id=f"guest-{i}", name=f"用餐者{i}（未建档）")
                                             for i in range(1, people - len(ids) + 1)]
                result = svc.handle_turn(owner, body.text, request_id=uuid4().hex,
                    command="update" if body.offline else None if body.command == "plan" else body.command,
                    settings_patch=patch, assistant=body.assistant,
                    planner_mode=not body.assistant, offline_plan=body.offline, explicit_settings_patch=body.settings_patch or {},
                    planning_members=planning_members, selected_member_ids=ids)
                save_job(owner, body, job_id, {"status": "completed", "result": result.model_dump(mode="json")})
        except Exception as exc:
            # No provider payload, stack trace, credentials or raw image enters history.
            message = str(exc) if isinstance(exc, (ValueError, LLMError, SessionBusy)) else "服务执行失败，请重试；原菜单保留。"
            save_job(owner, body, job_id, {"status": "failed", "error": message})

    @app.post("/api/plans", status_code=202)
    def plans(body: PlanRequest, who=Depends(identity)):
        owner = who["owner"]
        limited("plan:"+owner, 8)
        cid = body.conversation_id or ensure_conversations(app.state.db, owner)
        with app.state.db() as db:
            conversation_row(db, owner, cid)
        body.conversation_id = cid
        with app.state.guard:
            app.state.assistant_jobs = {k: v for k, v in app.state.assistant_jobs.items() if v['expires'] > time.time()}
            if owner_busy(owner):
                raise HTTPException(409, '上一项任务尚未结束')
            app.state.locks.setdefault(owner, threading.Lock())
            key = uuid4().hex
            if body.assistant:
                app.state.assistant_jobs[key] = {'owner': owner, 'expires': time.time()+600, 'data': {'status': 'queued'}}
            else:
                save(owner, 'job', {'status': 'queued', 'conversation_id': cid}, key)
        app.state.executor.submit(run_plan, key, owner, body)
        return {"job_id": key}

    @app.get("/api/jobs/{job_id}")
    def job(job_id: str, who=Depends(identity)):
        with app.state.guard:
            temporary = app.state.assistant_jobs.get(job_id)
            if temporary and temporary['owner'] == who['owner'] and temporary['expires'] > time.time():
                result = temporary['data']
                if result['status'] in ('completed', 'failed'):
                    del app.state.assistant_jobs[job_id]
                return result
        with app.state.db() as db:
            row = db.get(Entry, job_id)
            if not row or row.owner != who["owner"] or row.kind != "job":
                raise HTTPException(404)
            return row.data

    @app.post("/api/food-images/analyze")
    def image(file: UploadFile = File(...), who=Depends(identity)):
        limited("image:"+who["owner"], 5)
        data = file.file.read(2*1024*1024+1)
        try:
            result = calculate(PhotoProvider().predict(image=data), app.state.catalog.values())
        except PhotoError as exc:
            raise HTTPException(exc.status, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc))
        result.update(confirmed=False, question='', candidates=[{'label': r['name'], 'ingredient_ids': [r['ingredient_id']] if r['ingredient_id'] else [], 'uncertainties': r['assumptions']} for r in result['foods']],
                      food_data_version='demo-v1' if demo_mode() else app.state.food_db.manifest()['version'])
        key = save(who["owner"], "analysis", result)
        return {"id": key, **result}

    def photo_snapshot(owner, key):
        with app.state.db() as db:
            row = db.get(Entry, key)
            if not row or row.owner != owner or row.kind != 'analysis' or row.data.get('schema_version') != 1:
                raise HTTPException(404, '照片估算记录不存在，请重新上传')
            return row.data

    @app.post('/api/food-images/{analysis_id}/refine')
    def refine_image(analysis_id: str, body: PhotoRefinement, who=Depends(identity)):
        limited('image:'+who['owner'], 5)
        previous = photo_snapshot(who['owner'], analysis_id)
        try:
            prediction = prediction_from_snapshot(previous)
            if body.foods is not None:
                old = {(r.name, r.state, r.unit): r for r in prediction.foods}
                changed = any((r.name, r.state, r.unit) not in old for r in body.foods)
                prediction.foods = [r.model_copy(update={'per_100': old[(r.name, r.state, r.unit)].per_100})
                                    if (r.name, r.state, r.unit) in old else r for r in body.foods]
            else:
                changed = False
            if body.note.strip() or changed:
                prediction = PhotoProvider().predict(previous=prediction.model_dump(mode='json'),
                    note=body.note or '根据编辑后的食物名称、状态和数量重新估算对应食物的营养密度。')
            result = calculate(prediction, app.state.catalog.values(), body.consumed_fraction if body.consumed_fraction is not None else previous['consumed_fraction'])
        except PhotoError as exc:
            raise HTTPException(exc.status, str(exc)) from exc
        result.update(parent_analysis_id=analysis_id, food_data_version=previous['food_data_version'], confirmed=False)
        key = save(who['owner'], 'analysis', result)
        return {'id': key, **result}

    def nutrition(items, owner=None, revision=None):
        if not demo_mode():
            try:
                if revision:
                    repository = IngredientRepository(Store())
                    repository.use_snapshot(revision)
                    overrides = repository.overrides
                else:
                    overrides = owner_repository(owner).overrides if owner else None
                result = app.state.food_db.estimate([r.model_dump(exclude_none=True) for r in items], overrides=overrides)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
            nutrients = result.pop("nutrients")
            return {**dict(zip(("kcal", "protein", "carbs", "fat"), [nutrients[k] for k in NUTRIENTS[:4]])),
                    **result, "nutrients": nutrients, "complete": not result["missing_nutrients"],
                    "cost_complete": not result["missing_prices"]}
        totals = [0., 0., 0., 0.]
        for row in items:
            i = app.state.catalog.get(row.ingredient_id)
            if not i:
                raise HTTPException(422, "数据库暂不支持该食材："+row.ingredient_id)
            if row.unit and row.unit != i.amount_unit:
                raise HTTPException(422, f"{i.name or i.id}应使用{i.amount_unit}，当前输入单位不匹配")
            if not demo_mode() and any(v is None for v in i.nutrition):
                raise HTTPException(422, f"{i.name or i.id}核心营养不完整，不能给出完整营养估算")
            for n in range(4):
                if i.nutrition[n] is not None:
                    totals[n] += i.nutrition[n]*row.quantity/100
        return dict(zip(("kcal", "protein", "carbs", "fat"), [round(v, 1) for v in totals]))

    def check_analysis(owner, key):
        if key:
            with app.state.db() as db:
                row = db.get(Entry, key)
                if not row or row.owner != owner or row.kind != "analysis":
                    raise HTTPException(404, "识别记录不存在")

    @app.post("/api/nutrition/estimate")
    def estimate(body: Estimate, who=Depends(identity)):
        check_analysis(who["owner"], body.analysis_id)
        values = nutrition(body.items, who['owner'])
        result = {**body.model_dump(mode="json"), "nutrition": values, "confirmed": True,
                  "assumptions": "用户确认食材状态、可食部和g/ml用量；烹调损耗与隐藏调料未自动推断。",
                  "source": "演示数据" if demo_mode() else "逐条来源食品库版本 "+app.state.food_db.manifest()["version"]+"；有依据估算，非成品实测"}
        save(who["owner"], "estimate", result)
        return result

    @app.get("/api/food-logs")
    def logs(who=Depends(identity)):
        return db_entries(who["owner"], "food_log")

    @app.get('/api/journal-plans')
    def journal_plans(who=Depends(identity)):
        return db_entries(who['owner'], 'journal_plan')

    @app.post('/api/journal-plans')
    def import_journal_plan(body: JournalPlanRequest, who=Depends(identity)):
        owner = who['owner']
        ctx = ContextStore(app.state.db, owner, body.conversation_id).load('')
        revision = next((r for r in ctx.revisions if r.id == body.revision_id), None)
        if not revision or revision.audit.hard_errors:
            raise HTTPException(422, '该方案不存在或尚未通过校验')
        key = hashlib.sha256(f'{owner}:journal:{revision.id}:{body.start_date}'.encode()).hexdigest()
        snapshot = ctx.model_copy(deep=True)
        from food_agent.domain import Settings, Member
        snapshot.settings = Settings.model_validate(revision.context_snapshot.get('settings', ctx.settings.model_dump()))
        snapshot.members = [Member.model_validate(m) for m in revision.context_snapshot.get('members', [m.model_dump() for m in ctx.members])]
        snapshot.revisions = [revision]
        snapshot.current_revision_id = revision.id
        snapshot.messages = []
        snapshot.assistant_messages = []
        data = {'conversation_id': body.conversation_id, 'revision_id': revision.id,
                'start_date': body.start_date.isoformat(), 'context': snapshot.model_dump(mode='json'),
                'food_data_version': 'demo-v1' if demo_mode() else app.state.food_db.manifest()['version']}
        with app.state.db.begin() as db:
            if db.bind.dialect.name == 'sqlite':
                db.connection().exec_driver_sql('BEGIN IMMEDIATE')
            row = db.get(Entry, key)
            if not row:
                row = Entry(id=key, owner=owner, kind='journal_plan', data=data)
                db.add(row)
            result = dict(row.data)
        return {'id': key, **result}

    @app.post('/api/journal-plans/{plan_id}/food-logs')
    def record_planned_food(plan_id: str, body: PlannedFoodLog, who=Depends(identity)):
        owner = who['owner']
        with app.state.db() as db:
            row = db.get(Entry, plan_id)
            if not row or row.owner != owner or row.kind != 'journal_plan':
                raise HTTPException(404, '饮食计划不存在')
            snapshot = PlanningContext.model_validate(row.data['context'])
        revision = snapshot.current()
        meal = next((m for m in revision.meals if m.id == body.meal_id), None)
        if not meal or not any(p.member_id == body.member_id for d in meal.dishes for p in d.portions):
            raise HTTPException(422, '餐次或成员不存在')
        check_analysis(owner, body.analysis_id)
        result = {**body.model_dump(mode='json'), 'source_plan_id': plan_id,
                  'nutrition': nutrition(body.items, owner, revision),
                  'food_data_version': 'demo-v1' if demo_mode() else app.state.food_db.manifest()['version']}
        key = hashlib.sha256(f'{owner}:actual:{plan_id}:{meal.id}:{body.member_id}'.encode()).hexdigest()
        with app.state.db.begin() as db:
            if db.bind.dialect.name == 'sqlite':
                db.connection().exec_driver_sql('BEGIN IMMEDIATE')
            existing = db.get(Entry, key)
            if existing:
                return {'id': key, **existing.data}
            db.add(Entry(id=key, owner=owner, kind='food_log', data=result))
        return {'id': key, **result}

    @app.post("/api/food-logs")
    def log(body: FoodLog, who=Depends(identity)):
        if body.image_estimate_id:
            snapshot = photo_snapshot(who['owner'], body.image_estimate_id)
            result = {**body.model_dump(mode='json'), 'nutrition': snapshot['nutrition'],
                      'source': '照片估算', 'measured': False, 'photo_snapshot': snapshot,
                      'food_data_version': snapshot['food_data_version']}
            key = hashlib.sha256(f"{who['owner']}:photo-log:{body.request_id}".encode()).hexdigest()
            with app.state.db.begin() as db:
                if db.bind.dialect.name == 'sqlite':
                    db.connection().exec_driver_sql('BEGIN IMMEDIATE')
                existing = db.get(Entry, key)
                if existing:
                    if existing.data.get('image_estimate_id') != body.image_estimate_id:
                        raise HTTPException(409, '请求ID已用于另一份照片记录')
                    return {'id': key, **existing.data}
                db.add(Entry(id=key, owner=who['owner'], kind='food_log', data=result))
            return {'id': key, **result}
        check_analysis(who["owner"], body.analysis_id)
        result = {**body.model_dump(mode="json"), "nutrition": nutrition(body.items, who['owner']),
                  "food_data_version": "demo-v1" if demo_mode() else app.state.food_db.manifest()["version"]}
        return {"id": save(who["owner"], "food_log", result), **result}

    @app.get("/api/analytics/weekly")
    def analytics(who=Depends(identity)):
        rows = db_entries(who["owner"], "food_log")
        days = []
        for offset in range(6, -1, -1):
            d = (date.today()-timedelta(days=offset)).isoformat()
            selected = [r for r in rows if r["date"] == d]
            days.append({"date": d, "count": len(selected), **{k: None if not selected or any(r["nutrition"].get(k) is None for r in selected) else round(sum(r["nutrition"][k] for r in selected), 1) for k in ("kcal", "protein", "carbs", "fat")}})
        return {"days": days, "note": "仅统计实际记录；未记录不代表零摄入。"}

    @app.get("/api/inventory")
    def inventory(who=Depends(identity)):
        return db_entries(who["owner"], "inventory")

    @app.post("/api/inventory")
    def stock(body: Inventory, who=Depends(identity)):
        repository = owner_repository(who['owner'])
        catalog = {i.id:i for i in repository.all()}
        if not demo_mode():
            try:
                body.ingredient_id = repository.resolve(body.ingredient_id)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
        if body.ingredient_id not in catalog:
            raise HTTPException(422, "食材未收录")
        value = body.model_dump(mode="json")
        item = catalog[body.ingredient_id]
        if value["unit"] and value["unit"] != item.amount_unit:
            raise HTTPException(422, "庫存单位与规范食材单位不一致")
        if not value["unit"]:
            value["unit"] = item.amount_unit
        return {"id": save(who["owner"], "inventory", value)}

    @app.delete("/api/inventory/{key}")
    def remove_stock(key: str, who=Depends(identity)):
        with app.state.db.begin() as db:
            row = db.get(Entry, key)
            if not row or row.owner != who["owner"] or row.kind != "inventory":
                raise HTTPException(404)
            row.kind = "inventory_archived"
        return {"ok": True}

    @app.get("/api/fitness")
    def fitness(who=Depends(identity)):
        rows = db_entries(who["owner"], "fitness")
        return rows[0] if rows else Fitness().model_dump()

    @app.put("/api/fitness")
    def save_fitness(body: Fitness, who=Depends(identity)):
        if any(d not in range(7) for d in body.training_days) or len(set(body.training_days)) != len(body.training_days):
            raise HTTPException(422, "训练日应为0到6且不重复")
        save(who["owner"], "fitness", body.model_dump(), who["owner"]+":fitness")
        return body

    @app.get("/api/export")
    def export(who=Depends(identity)):
        owner = who['owner']
        ensure_conversations(app.state.db, owner)
        payload = {'conversations': db_entries(owner, 'conversation'), 'journal_plans': db_entries(owner, 'journal_plan')}
        return Response(json.dumps(payload, ensure_ascii=False, indent=2), media_type="application/json", headers={"Content-Disposition": 'attachment; filename="meal-history.json"'})

    dist = Path(__file__).resolve().parents[1]/"frontend"/"dist"
    if dist.exists():
        app.mount("/assets", StaticFiles(directory=dist/"assets"), name="assets")
        @app.get("/{path:path}")
        def index(path: str):
            if path.startswith("api/"):
                raise HTTPException(404)
            return FileResponse(dist/"index.html")
    return app
