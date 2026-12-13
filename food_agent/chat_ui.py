"""Streamlit chat frontend. All events flow through ConversationService."""
from __future__ import annotations

import json
import os
from pathlib import Path

import streamlit as st
import streamlit.components.v1 as components

from .conversation import ConversationService
from .domain import uid
from .storage import SessionBusy, Store


browser_token = components.declare_component("food_agent_session", path=str(Path(__file__).parent / "browser_session"))


def render_plan_details(revision, context, suffix=""): 
    st.caption(f"版本 {revision.id[:8]} · {revision.source} · {revision.created_at}")
    st.caption("价格与营养包含演示估算；不是医疗饮食处方。用量按生的可食部分g/ml，液体按ml。")
    names = {m.id: m.name for m in context.members}
    names.update({m["id"]: m["name"] for m in revision.context_snapshot.get("members", [])})
    for meal in revision.meals:
        st.markdown(f"**第{meal.day}天 · {meal.meal_type}**")
        for dish in meal.dishes:
            st.write(f"{dish.role} · {dish.name}（{dish.prep_minutes}分钟）")
            st.caption(f"菜品ID：{dish.id} · 计划温度：{dish.serving_temperature}")
            for portion in dish.portions:
                amounts = "、".join(f"{k} {v:g}" for k, v in portion.ingredients.items())
                ns = revision.audit.dish_nutrition.get(dish.id, {}).get(portion.member_id, [])
                nutrition = ("；约 " + ("缺数据" if ns[0] is None else f"{ns[0]:.0f}") + " kcal / 蛋白质 " + ("缺数据" if ns[1] is None else f"{ns[1]:.1f}") + "g") if ns else ""
                st.write(f"{names.get(portion.member_id, portion.member_id)}：{amounts}{nutrition}")
                if portion.preparation:
                    st.write("成员做法调整："+portion.preparation)
            for index, step in enumerate(dish.steps, 1):
                st.write(f"{index}. {step}")
    st.markdown("**采购清单**")
    st.dataframe(revision.audit.shopping, hide_index=True, width="stretch")
    st.write("采购估算总计：" + ("费用待补，不能判定预算通过" if revision.audit.total_cost is None else f"¥{revision.audit.total_cost:.2f}"))
    rows = [{"成员": names.get(mid, mid), "天数": day, "热量(kcal)": values[0], "蛋白质(g)": values[1],
             "碳水(g)": values[2], "脂肪(g)": values[3]} for mid, days in revision.audit.member_daily.items() for day, values in days.items()]
    st.dataframe(rows, hide_index=True, width="stretch")
    for label, messages in (("程序硬约束", revision.audit.hard_errors), ("营养目标", revision.audit.nutrition),
                            ("特殊要求", revision.audit.special), ("证据完整性", revision.audit.evidence), ("数据与估算", revision.audit.data)):
        st.markdown("**"+label+"**")
        for value in messages:
            st.write("• "+value)
        if not messages:
            st.caption("未发现对应问题（不代表医学安全认证）。")
    for e in revision.evidence:
        st.write(f"[{e.id}] {e.title} · {'正文片段' if e.full_text else '仅摘要'}")
        if e.url:
            st.markdown(f"[查看原始来源]({e.url})")
        st.caption(f"{e.kind} · 获取时间 {e.retrieved_at}")
        st.text(e.passage)
    st.download_button("导出此版本JSON", revision.model_dump_json(indent=2), file_name=f"menu-{revision.id[:8]}.json",
                       mime="application/json", key="download-"+revision.id+suffix)


def render_plan(revision, context, suffix=""):
    names = {m["id"]: m["name"] for m in revision.context_snapshot.get("members", [])}
    names.update({m.id: m.name for m in context.members if m.id not in names})
    planned_days = revision.context_snapshot.get("settings", {}).get("days", len({meal.day for meal in revision.meals}))
    st.caption(f"规划周期：{planned_days}天 · 餐次：{len(revision.meals)}/{planned_days*3}")
    for meal in revision.meals:
        st.markdown(f"**第{meal.day}天 · {meal.meal_type}**")
        rows = []
        for dish in meal.dishes:
            amounts = {}
            for portion in dish.portions:
                for ingredient, quantity in portion.ingredients.items():
                    amounts[ingredient] = amounts.get(ingredient, 0) + quantity
            energy = sum(n[0] for n in revision.audit.dish_nutrition.get(dish.id, {}).values())
            rows.append({"菜品": dish.name, "食材（全家g/ml）": "、".join(f"{k} {v:g}" for k, v in amounts.items()), "全家热量(kcal)": round(energy)})
        st.dataframe(rows, hide_index=True, width="stretch")
    st.markdown("**采购清单**")
    st.dataframe([{k: r[k] for k in ("食材", "数量", "单位")} for r in revision.audit.shopping], hide_index=True, width="stretch")
    st.write("采购估算总计：" + ("费用待补，不能判定预算通过" if revision.audit.total_cost is None else f"¥{revision.audit.total_cost:.2f}"))
    rows = [{"成员": names.get(mid, mid), "第几天": day, "热量(kcal)": round(v[0]) if v[0] is not None else None, "蛋白质(g)": round(v[1], 1) if v[1] is not None else None,
             "碳水(g)": round(v[2], 1), "脂肪(g)": round(v[3], 1)} for mid, days in revision.audit.member_daily.items() for day, v in days.items()]
    energies = [v[0] for days in revision.audit.member_daily.values() for v in days.values()]
    total = sum(energies) if all(v is not None for v in energies) else None
    st.markdown("**全家本次规划总热量：" + ("缺数据" if total is None else f"约 {total:.0f} kcal") + "**")
    st.dataframe(rows, hide_index=True, width="stretch")
    deviations = [n for n in revision.audit.nutrition if "偏离" in n or "低于" in n]
    unspecified = any("未提供" in n for n in revision.audit.nutrition)
    if deviations:
        st.write("营养目标："+"；".join(deviations))
    elif unspecified:
        st.write("营养目标：部分成员未设定量化目标，暂不判定达标。")
    else:
        st.write("营养目标：通过当前已设置目标的核算检查。")
    requirements = revision.context_snapshot.get("requirements", [])
    if any("胆固醇" in r.get("original", "") for r in requirements):
        st.caption("低胆固醇偏好已纳入搭配；当前数据不含胆固醇数值，不能定量判断达标。")
    st.caption("用量为生的可食部分；热量、营养和价格为估算。")
    if st.toggle("查看做法、依据与审核明细", key="details-"+revision.id+suffix):
        render_plan_details(revision, context, suffix)


def persistent_allowed():
    if os.getenv("FOOD_AGENT_PERSISTENCE", "auto") == "disabled":
        return False
    try:
        headers = st.context.headers
        host = headers.get("Host", "localhost").split(":")[0]
        return host in ("localhost", "127.0.0.1", "::1") or headers.get("X-Forwarded-Proto", "") == "https"
    except Exception:
        return False


def main():
    st.set_page_config(page_title="人间食事", page_icon="🍲", layout="wide")
    st.title("🍲 人间食事")
    st.caption("一起商量每一餐 · 菜单、采购、营养与来源随对话同步")
    persistent = persistent_allowed()
    if persistent and "service" not in st.session_state:
        st.session_state["service"] = ConversationService()
    service = st.session_state.get("service")
    if persistent:
        token = browser_token(key="browser-session")
        if token == "storage-unavailable":
            st.warning("浏览器禁用了本地存储，本次仅保留打开期间的对话。")
            st.session_state.setdefault("volatile_token", Store.new_token())
            token = st.session_state["volatile_token"]
        elif not token:
            st.info("正在恢复你的匿名对话…")
            st.stop()
    else:
        st.session_state.setdefault("volatile_token", Store.new_token())
        token = st.session_state["volatile_token"]
        if "volatile_service" not in st.session_state:
            import tempfile
            temp = tempfile.TemporaryDirectory(prefix="food-agent-session-")
            st.session_state["volatile_directory"] = temp
            st.session_state["volatile_service"] = ConversationService(Store(Path(temp.name)/"session.sqlite3"))
        service = st.session_state["volatile_service"]
        st.info("当前连接未启用持久历史，仅保留本次打开期间的对话；通过HTTPS访问可恢复7天匿名历史。")
    context = service.store.load(token)

    def turn(text, **kwargs):
        with st.spinner("正在理解要求、查询或核算…"):
            try:
                result = service.handle_turn(token, text, request_id=uid(), **kwargs)
                st.session_state["last_turn"] = result.model_dump()
            except SessionBusy as exc:
                st.warning(str(exc))
                return
        st.rerun()

    with st.sidebar:
        st.header("家庭与基础参数")
        st.caption("聊天可以表达这里没有的要求；这些参数只是摘要。")
        s = context.settings
        with st.form("settings"):
            people = st.number_input("用餐人数", 1, 10, s.people)
            days = st.number_input("规划天数", 1, 7, s.days)
            budget = st.number_input("总预算（元）", 1., 100000., float(s.budget))
            minutes = st.number_input("每餐准备时间上限（分钟）", 1, 480, s.max_prep_minutes)
            preferences = st.text_input("偏好（逗号分隔）", ",".join(s.preferences))
            allergies = st.text_input("全家过敏/忌口（逗号分隔）", ",".join(s.allergies))
            kcal = st.number_input("成人热量目标（0表示未指定）", 0, 6000, int(s.calorie_target or 0), step=100)
            protein = st.number_input("成人蛋白质目标（0表示未指定）", 0, 300, int(s.protein_target or 0))
            if st.form_submit_button("保存基础参数"):
                patch = {"people": people, "days": days, "budget": budget, "max_prep_minutes": minutes,
                         "preferences": [v.strip() for v in preferences.replace("，", ",").split(",") if v.strip()],
                         "allergies": [v.strip() for v in allergies.replace("，", ",").split(",") if v.strip()],
                         "calorie_target": kcal or None, "protein_target": protein or None}
                turn("更新基础参数："+json.dumps(patch, ensure_ascii=False), command="update", settings_patch=patch)
            if st.form_submit_button("按当前参数生成菜单", type="primary"):
                patch = {"people": people, "days": days, "budget": budget, "max_prep_minutes": minutes,
                         "preferences": [v.strip() for v in preferences.replace("，", ",").split(",") if v.strip()],
                         "allergies": [v.strip() for v in allergies.replace("，", ",").split(",") if v.strip()],
                         "calorie_target": kcal or None, "protein_target": protein or None}
                turn("按照当前侧栏参数和对话要求规划菜单", command="plan", settings_patch=patch)
        for member in context.members:
            st.write(f"**{member.name}** · {member.age if member.age is not None else '未说明年龄'}")
            st.caption("；".join(member.background+member.allergies) or "可在对话中补充年龄、忌口、背景和份量要求")
        with st.expander("已记录的特殊要求", expanded=bool(context.requirements)):
            for r in context.requirements:
                st.write(r.original)
                st.caption(f"{r.interpretation} · 第{r.start_day}–{r.end_day}天 · {r.status} · {r.check}")
        if context.pending_questions:
            st.warning("待补充："+"；".join(context.pending_questions))
        if st.button("撤销上次菜单修改", disabled=not context.current()):
            turn("撤销上次菜单修改", command="undo")
        if st.button("离线基础演示"):
            turn("离线基础演示", command="update")
        if st.button("清除本浏览器的对话历史"):
            try:
                service.store.clear(token)
                st.session_state.pop("last_turn", None)
                st.rerun()
            except SessionBusy as exc:
                st.warning(str(exc))
        st.caption("匿名历史默认保留7天；原始图片不长期保存。" if persistent else "本次关闭后不恢复聊天；原始图片不长期保存。")

    if not context.messages:
        st.info("例如：两个人安排三天饮食，预算120元，其中一人有糖尿病。也可以上传食材图片，或在生成后直接要求换菜。")
    for message in context.messages:
        with st.chat_message(message.role):
            st.markdown(message.content)
            for attachment in message.attachments:
                st.caption(attachment)
            if message.revision_id:
                revision = next((r for r in context.revisions if r.id == message.revision_id), None)
                if revision:
                    with st.expander("查看当时的菜单版本"):
                        render_plan(revision, context, suffix=message.id)

    if context.image_candidates:
        st.subheader("确认或纠正图片候选")
        st.json(context.image_candidates)
        catalog = service.repository.all()
        with st.form("image-confirm"):
            selected = st.multiselect("确认可用于规划的食材（可纠正识别结果）", [i.id for i in catalog])
            st.caption("请填写g/ml数量。这是规划参考，不自动抵扣家庭库存。")
            quantities = st.data_editor([{"食材": i.id, "数量": 0., "单位": i.amount_unit} for i in catalog], disabled=["食材", "单位"], hide_index=True, key="image-amounts")
            if st.form_submit_button("确认食材与数量"):
                records = [{"ingredient_id": r["食材"], "quantity": r["数量"], "unit": r["单位"]} for r in quantities if r["食材"] in selected]
                if records:
                    turn("已确认图片中的食材与数量", command="update", image_confirmation=records)
                else:
                    st.warning("请选择食材并填写数量。")
        if st.button("取消本次图片候选"):
            turn("取消本次图片", command="image")

    current = context.current()
    if current:
        with st.expander("当前方案", expanded=True):
            if (current.context_snapshot.get("settings") != context.settings.model_dump()
                or current.context_snapshot.get("requirements") != [r.model_dump() for r in context.requirements]
                or current.context_snapshot.get("members") != [m.model_dump() for m in context.members]):
                st.warning("需求已更新；下方保留的是旧版方案，请重新规划或明确修改。")
            render_plan(current, context)

    with st.popover("🍲 食事小助手"):
        st.caption("擅长饮食、营养和烹饪，也可以聊日常、答学习问题、写代码；修改菜单请在主对话提出。")
        for m in context.assistant_messages:
            with st.chat_message(m.role):
                st.markdown(m.content)
        with st.form("assistant-form", clear_on_submit=True):
            question = st.text_input("问问小助手", placeholder="问饮食、聊日常，或让我写一个冒泡排序…")
            if st.form_submit_button("询问") and question.strip():
                turn(question, assistant=True)

    submission = st.chat_input("说说你的饮食要求，或告诉我哪道菜想换掉…", accept_file="multiple", file_type=["jpg", "jpeg", "png", "webp", "gif"])
    if submission:
        text = submission.text if hasattr(submission, "text") else str(submission)
        files = submission.files if hasattr(submission, "files") else []
        if len(files) > 3 or any(f.size > 2*1024*1024 for f in files):
            st.error("每条消息最多3张图片，每张最多2MB。")
        else:
            turn(text, images=[f.getvalue() for f in files])
