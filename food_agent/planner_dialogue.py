"""Website planner policy: clarify or return an audited menu, never idle acknowledgments."""
import re
from .domain import Decision


def wants_draft(text):
    if re.search(r"(?:不要|别|暂不|先不)(?:再)?(?:生成|规划|执行)",text):
        return False
    return bool(re.search(r"直接(?:生成|安排|规划|做|给)|开始执行|生成吧|先生成|先给.*(?:菜单|方案)|不用再问|不必再问|你(?:来)?决定|看着办|按默认|随便安排",text))


def explicit_removals(context,text):
    # Recent failed instructions remain user instructions on a short 'go ahead'.
    instruction=text
    if wants_draft(text):
        instruction="\n".join(m.content for m in context.messages[-8:] if m.role=="user")
    if re.search(r"只(?:保留|留|给|要).{0,4}(?:我|自己).{0,5}(?:一|1)(?:个)?人|只保留我(?:自己)?",instruction):
        return [m.id for m in context.members[1:]]
    removed=[]
    for i,member in enumerate(context.members,1):
        aliases=[member.id,member.name,"成员"+str(i),"成员"+{"1":"一","2":"二","3":"三","4":"四","5":"五"}.get(str(i),str(i))]
        if any(re.search(r"(?:移除|删除|去掉|不包括|不含)\s*"+re.escape(alias)+r"(?![0-9])",instruction) for alias in aliases):
            removed.append(member.id)
    return removed


def prepare(context,decision,text,ui_patch,explicit_patch=None):
    decision=decision.model_copy(deep=True)
    edited = ui_patch if explicit_patch is None else explicit_patch
    conflicts = [key for key in ('people', 'days', 'budget')
                 if key in (edited or {}) and key in decision.settings_patch
                 and edited[key] != decision.settings_patch[key]]
    if conflicts:
        labels = {'people': '人数', 'days': '天数', 'budget': '总预算'}
        return Decision(intent='clarify', questions=[
            f"{labels[key]}在输入框中为{edited[key]}，文字中为{decision.settings_patch[key]}，请确认以哪个为准。"
            for key in conflicts], questions_resolved=True)
    # UI changes and language are one transaction; conflicts require confirmation.
    decision.settings_patch={**(ui_patch or {}),**decision.settings_patch}
    removed=explicit_removals(context,text)
    if decision.remove_member_ids and not set(decision.remove_member_ids)<=set(removed):
        raise ValueError("请明确要移除哪位成员；直接生成不会自动删除成员或忌口。")
    decision.remove_member_ids=removed
    if removed:
        decision.settings_patch["people"]=len(context.members)-len(removed)
        decision.questions_resolved=True
        decision.questions=[q for q in decision.questions if not any(t in q for t in ("人数","几个","几人","几个人","两人","成员"))]
    force=wants_draft(text) or decision.proceed_with_assumptions
    if force:
        decision.proceed_with_assumptions=True
        decision.intent="replace" if decision.intent=="replace" else "plan"
        decision.questions=[];decision.questions_resolved=True
        assumptions=list(decision.assumptions)
        for question in dict.fromkeys(context.pending_questions):
            if any(word in question for word in ("过敏","忌口")):
                assumptions.append("未补充的过敏信息不视为无过敏；保留全部已知忌口，其他食材请食用前自行确认。")
            elif any(word in question for word in ("训练","运动")):
                assumptions.append("训练日未指定日期，训练前后餐仅作为训练日可选安排，不额外计入每日三餐。")
            elif any(word in question for word in ("年龄","几岁")):
                assumptions.append("未提供的年龄不作推断；不为儿童套用成人热量目标，份量先作为待确认草案。")
            elif "凉" in question:
                assumptions.append("含义未完全明确的吃凉限制，暂按温热食用、避免凉拌和冰镇处理。")
            else:
                assumptions.append("未补充的问题“"+question+"”暂按已有条件和常见家常搭配处理，可继续修改。")
        if not assumptions:
            assumptions=["未明确的口味和搭配按常见家常餐处理，保留已知人数、预算和忌口；未确认的营养目标不自行设定。"]
        decision.assumptions=list(dict.fromkeys(assumptions))
    elif decision.intent in ("update","clarify") and not decision.questions:
        decision.intent="plan"
    elif decision.intent=="question":
        decision.intent="clarify"
        decision.questions=decision.questions or ["这次希望安排什么样的膳食方案？可以告诉我人数、口味，或说“直接生成”；其他问答可以交给小助手。"]
        decision.questions_resolved=True
        decision.reply=""
    return decision


def apply_defaults(context,decision):
    context.planning_assumptions=list(decision.assumptions)
    if not decision.proceed_with_assumptions:
        return
    context.pending_questions=[]
    for requirement in context.requirements:
        if requirement.status=="needs_clarification":
            requirement.status="confirmed"
            if "凉" in requirement.original:
                requirement.rule="warm";requirement.check="programmatic"
                requirement.interpretation="暂按温热食用、避免凉拌/冰镇；原话保留："+requirement.original
            else:
                requirement.interpretation+="；用户要求直接生成，暂作保守草案，原始限制保留"
    if context.image_candidates:
        context.planning_assumptions.append("图片种类与份量尚未确认，本次不将图片候选当作已确认食材或库存。")
        context.image_candidates=[]


def render_plan(context,revision,explanation=None):
    s=context.settings
    lines=["## 你的膳食规划",f"{s.people} 人 · {s.days} 天 · 每天三餐 · 总预算 ¥{s.budget:.2f}"]
    if context.planning_assumptions:
        lines += ["### 本次假设（可继续修改）"]+["- "+x for x in context.planning_assumptions]
    for day in range(1,s.days+1):
        lines.append(f"### 第{day}天")
        for meal in revision.meals:
            if meal.day==day:
                lines.append("- "+meal.meal_type+"："+"、".join(d.name for d in meal.dishes))
    cost = "费用待补，不能判定预算通过" if revision.audit.total_cost is None else f"¥{revision.audit.total_cost:.2f}"
    lines += ["### 采购与营养估算",f"- 总采购费用：{cost}（按记录价格估算；来源、可食率和缺口见核验说明）"]
    for member in context.members:
        for day,values in revision.audit.member_daily.get(member.id,{}).items():
            rendered = ["缺数据" if value is None else f"{value:.0f}" if index == 0 else f"{value:.1f}" for index, value in enumerate(values)]
            lines.append(f"- {member.name} · 第{day}天：{rendered[0]} kcal，蛋白质 {rendered[1]} g（按食材标注状态及可食部核算）")
    warnings=[n for n in revision.audit.nutrition if "偏离" in n or "低于" in n]
    if warnings:
        lines += ["### 需要注意"]+["- "+n for n in warnings]
    if explanation:
        lines += ["### 搭配说明",explanation.overview]+["- "+n for n in explanation.notes]
    lines += ["具体份量、步骤和采购清单见下方；可直接告诉我要调整哪一餐。"]
    return "\n".join(lines)
