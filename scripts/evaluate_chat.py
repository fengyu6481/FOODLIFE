"""Four-mode replacement ablation on identical fixed synthetic tasks.

This evaluates editing/calculation, not medical safety or citation entailment.
Run from project root: python -m scripts.evaluate_chat --output validation/ablation.jsonl
Requires a real DeepSeek key. There is no mock fallback and no hidden judging LLM.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import tempfile
import time

from food_agent.chat_provider import DeepSeekChatProvider
from food_agent.conversation import ConversationService
from food_agent.domain import Decision, Dish, Meal, Member, Message, MenuProposal, PlanRevision, PlanningContext, Portion, Requirement
from food_agent.knowledge import EvidenceProvider, IngredientRepository
from food_agent.plan_tools import allowed_pool, audit_plan
from food_agent.storage import Store


def tasks():
    """30 frozen parameter combinations, also written to the result manifest."""
    families = ["ordinary", "warm", "allergy", "vegan", "child"]
    return [{"id": f"{family}-{i+1}", "family": family, "budget": [60, 90, 120][i % 3],
             "replacement": ["换成不同食材的主菜", "换成豆腐为主的菜", "换成鸡蛋为主的菜"][i % 3],
             "minutes": [30, 45][i // 3]} for family in families for i in range(6)]


def initial(case, repository):
    context = PlanningContext()
    context.settings.budget = case["budget"]
    context.settings.max_prep_minutes = case["minutes"]
    if case["family"] == "warm":
        context.requirements = [Requirement(original="今天只吃温热，避免凉拌", interpretation="所有菜温热", rule="warm", check="programmatic", end_day=1)]
    if case["family"] == "allergy":
        context.members[0].allergies = ["牛奶", "海鲜"]
    if case["family"] == "vegan":
        context.settings.preferences = ["纯素"]
        # Avoid an intentionally impossible egg request in the vegan family.
        if "鸡蛋" in case["replacement"]:
            case = {**case, "replacement": "换成菌菇和豆腐为主的菜"}
    if case["family"] == "child":
        context.members[1].age = 8
        context.members[1].background = ["儿童，无已知忌口"]
    meals = []
    for day, slot in [(1, "早餐"), (1, "午餐"), (1, "晚餐")]:
        dishes = []
        for role, name, ingredient, amount in [("主食", "蒸米饭", "大米", 90), ("主菜", "清煮豆腐", "豆腐", 150), ("配菜", "清煮菠菜", "菠菜", 120)]:
            dishes.append(Dish(id=slot+role, name=name, role=role, portions=[Portion(member_id=m.id, ingredients={ingredient: amount*(.7 if m.age == 8 else 1)}) for m in context.members],
                               prep_minutes=20, serving_temperature="warm", steps=[f"将{ingredient}充分加热后温热食用。"] ))
        meals.append(Meal(id=slot, day=day, meal_type=slot, dishes=dishes))
    audit = audit_plan(context, meals, repository)
    assert audit.passed, audit.hard_errors
    revision = PlanRevision(request="固定初始菜单", meals=meals, audit=audit)
    context.revisions = [revision]
    context.current_revision_id = revision.id
    request = "只把第一天午餐的清煮豆腐"+case["replacement"]+"，其他所有菜品、用量、ID及家庭要求保持不变。"
    context.messages = [Message(role="user", content=request)]
    return context, request


def run(case, mode):
    started = time.monotonic()
    row = {"case": case["id"], "mode": mode, "model": "deepseek-flash"}
    with tempfile.TemporaryDirectory() as folder:
        store = Store(Path(folder)/"eval.sqlite3")
        provider = DeepSeekChatProvider()
        service = ConversationService(store, provider)
        context, request = initial(case, service.repository)
        before = context.current()
        target = before.meals[1].dishes[1]
        evidence = []
        candidate = None
        try:
            if mode == "direct":
                # The baseline receives identical raw requirements and initial
                # menu plus output schema, but no ingredient/calculation tools.
                payload = {"request": request, "requirements": case, "family": context.model_dump(exclude={"revisions", "messages"}), "menu": [m.model_dump() for m in before.meals]}
                result = provider.complete([{"role": "system", "content": "你是饮食助手，完成用户要求，以JSON返回完整菜单。Schema:"+json.dumps(MenuProposal.model_json_schema(), ensure_ascii=False)},
                                            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}], structured=True)
                candidate = MenuProposal.model_validate_json(result.content).meals
                accepted = True
            elif mode == "state_tools":
                candidate = provider.propose(context, allowed_pool(context, service.repository), [], [], target=None)
                accepted = True  # audit reported, no rejection/revision mechanism
            else:
                if mode == "retrieval":
                    evidence = service.evidence.local("家庭 膳食 温热 儿童")
                class FixedEvidence:
                    notices = []
                    def retrieve(self, *args, **kwargs):
                        return evidence
                service.evidence = FixedEvidence()
                result = service._plan(context, request, Decision(intent="replace", target_dish_id=target.id), [])
                accepted = result.status == "committed"
                candidate = context.current().meals if accepted else None
                row["reply"] = result.reply
            if candidate:
                audit = audit_plan(context, candidate, service.repository, evidence)
                old = {d.id: d.model_dump() for m in before.meals for d in m.dishes}
                new = {d.id: d.model_dump() for m in candidate for d in m.dishes}
                unchanged = set(old) == set(new) and all(old[k] == new[k] for k in old if k != target.id)
                changed = target.id in new and old[target.id] != new[target.id]
                row.update(hard_errors=audit.hard_errors, hard_constraint_pass=audit.passed,
                           exact_edit=unchanged and changed, non_target_unchanged=unchanged,
                           total_cost=audit.total_cost, meals=[m.model_dump() for m in candidate],
                           numeric_output="deterministic_tool" if mode != "direct" else "not_scored_no_numeric_claim_requested",
                           evidence_linked_dishes=sum(bool(d.evidence_ids) for m in candidate for d in m.dishes),
                           evidence_entailment=None)
            row["accepted"] = accepted
            row["completed"] = bool(candidate and row.get("hard_constraint_pass") and row.get("exact_edit"))
        except Exception as exc:
            row.update(accepted=False, completed=False, error=type(exc).__name__+": "+str(exc)[:400])
        row["usage"] = provider.usage
        row["seconds"] = round(time.monotonic()-started, 3)
        row["evidence_sources"] = [e.model_dump() for e in evidence]
    return row


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", default="validation/ablation.jsonl")
    parser.add_argument("--limit", type=int, default=30)
    parser.add_argument("--workers", type=int, default=2)
    args = parser.parse_args()
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    cases = tasks()[:args.limit]
    modes = ["direct", "state_tools", "audited_edit", "retrieval"]
    manifest = {"cases": cases, "modes": modes, "scope": "fixed-menu replacement ablation; not full workflow, medical, vision or citation-entailment evaluation", "tasks_sha256": hashlib.sha256(json.dumps(cases, sort_keys=True).encode()).hexdigest()}
    output.with_suffix(".manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    previous = [json.loads(line) for line in output.read_text(encoding="utf-8").splitlines()] if output.exists() else []
    done = {(r["case"], r["mode"]) for r in previous}
    with ThreadPoolExecutor(max_workers=args.workers) as pool, output.open("a", encoding="utf-8") as stream:
        futures = [pool.submit(run, c, mode) for c in cases for mode in modes if (c["id"], mode) not in done]
        for future in as_completed(futures):
            row = future.result()
            stream.write(json.dumps(row, ensure_ascii=False)+"\n")
            stream.flush()
            print(row["case"], row["mode"], row["completed"], row["seconds"], flush=True)
    rows = [json.loads(line) for line in output.read_text(encoding="utf-8").splitlines()]
    summary = {}
    for mode in modes:
        group = [r for r in rows if r["mode"] == mode]
        summary[mode] = {"tasks": len(group), "completed": sum(r["completed"] for r in group), "exact_edit": sum(r.get("exact_edit", False) for r in group),
                         "hard_constraint_pass": sum(r.get("hard_constraint_pass", False) for r in group), "rejected_or_error": sum(not r["accepted"] for r in group),
                         "mean_seconds": sum(r["seconds"] for r in group)/len(group),
                         "input_tokens": sum(r["usage"]["input_tokens"] for r in group), "output_tokens": sum(r["usage"]["output_tokens"] for r in group),
                         "evidence_entailment": "requires manual annotation; not inferred from keyword matches", "monetary_cost": "not calculated; use current billing rates with token counts"}
    output.with_suffix(".summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
