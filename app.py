"""Run with: streamlit run app.py

The core pipeline is also usable without Streamlit:
python -m food_agent.cli
"""
try:
    import streamlit as st
except ImportError:  # pragma: no cover
    st = None

from food_agent.llm import LLMError, configured_provider
from food_agent.models import UserProfile
from food_agent.pipeline import plan_meals
from dataclasses import asdict


def _render_result(result) -> None:
    st.info(f"当前菜品规划来源：{result.planning_source}")
    if "失败回退" in result.planning_source:
        st.warning("模型菜品输出未通过校验或请求失败，已切换为离线食材组合。")
        for line in result.trace:
            if "失败：" in line:
                st.write(line)
    st.subheader("食材方案")
    st.caption("先筛选食材并估算用量，再按菜品实际用量修订；数量单位为计价单位 kg/L。价格和营养为本地演示估算。")
    st.dataframe([{k: row[k] for k in ("id", "类别", "单价", "计价单位", "初步数量", "实际采购数量", "实际费用")}
                  for row in result.ingredient_plan], use_container_width=True, hide_index=True)
    if result.dish_candidates:
        st.subheader("菜品识别")
        st.json([c.__dict__ for c in result.dish_candidates])
    st.subheader("菜单")
    st.dataframe([{"天数": m.day, "餐次": m.meal_type, "菜品": m.recipe.name,
                   "人均热量估算(kcal)": m.recipe.calories, "人均蛋白质估算(g)": m.recipe.protein_g,
                   "预计准备(min)": m.recipe.prep_minutes} for m in result.meals],
                  use_container_width=True, hide_index=True)
    with st.expander("菜品食材用量与制作步骤"):
        st.caption("下列用量为每人一份；固体 g，牛奶与油 ml，谷物为生重。")
        for meal in result.meals:
            st.markdown(f"**第{meal.day}天{meal.meal_type}：{meal.recipe.name}**")
            st.write(meal.recipe.ingredients)
            for index, step in enumerate(meal.recipe.steps, 1):
                st.write(f"{index}. {step}")
    st.subheader("采购清单")
    st.dataframe([x.__dict__ for x in result.shopping_list], use_container_width=True, hide_index=True)
    report = result.verification
    (st.success if report.passed else st.warning)("验证通过：满足硬约束" if report.passed else "需要调整：发现约束或不确定性提示")
    for msg in report.messages + report.nutrition_warnings + report.allergy_violations + report.uncertainty_warnings:
        st.write("- " + msg)
    with st.expander("检索证据与 Agent 执行轨迹"):
        st.json({"evidence": [e.__dict__ for e in result.evidence], "trace": result.trace,
                 "support_rate": report.evidence_support_rate})


def main() -> None:
    if st is None:
        raise SystemExit("未安装 Streamlit。请运行: pip install -r requirements.txt")
    st.set_page_config(page_title="食刻智选", page_icon="🍽️", layout="wide")
    st.title("🍽️ 食刻智选")
    st.caption("约束筛选食材 → 菜品生成 → 采购、预算与每日营养审核")
    provider = configured_provider()
    st.info(f"当前文本解析模式：{provider.name}")
    st.subheader("自然语言需求（可选）")
    request_text = st.text_area("例如：两个人安排三天饮食，预算 120 元，海鲜过敏，每餐不超过 30 分钟。", height=90)
    if st.button("解析需求"):
        try:
            parsed = provider.parse_user_request(request_text)
            st.session_state["parsed_profile"] = parsed
            st.session_state["parsed_text"] = request_text
            # Explicitly synchronize widget state. Streamlit's `default` is
            # only applied on first creation and otherwise keeps old values.
            st.session_state["people"] = parsed.people
            st.session_state["days"] = parsed.days
            st.session_state["budget"] = float(parsed.budget)
            st.session_state["calories"] = int(parsed.calorie_target)
            st.session_state["protein"] = int(parsed.protein_target)
            st.session_state["prep"] = parsed.max_prep_minutes
            st.session_state["preferences"] = list(parsed.preferences)
            st.session_state["allergies"] = list(parsed.allergies)
            st.session_state.pop("plan_result", None)
            st.success("需求已解析，请检查侧边栏字段后再生成方案。")
            st.rerun()
        except LLMError as exc:
            st.session_state.pop("parsed_profile", None)
            st.session_state.pop("plan_result", None)
            st.error(str(exc))
    parsed = st.session_state.get("parsed_profile")
    if parsed:
        with st.expander("模型解析的结构化需求", expanded=True):
            st.json(asdict(parsed))
            st.caption("检查并修改侧边栏字段，确认后才生成菜品。")
    changed_text = bool(parsed and st.session_state.get("parsed_text") != request_text)
    if changed_text:
        st.warning("自然语言需求已修改，请重新解析，避免用旧约束生成菜单。")
    elif request_text.strip() and not parsed:
        st.warning("这段文本尚未解析。直接生成将使用侧边栏表单，请先解析以应用文本中的忌口。")
    st.session_state.setdefault("people", int(parsed.people) if parsed else 2)
    st.session_state.setdefault("days", int(parsed.days) if parsed else 1)
    st.session_state.setdefault("budget", float(parsed.budget) if parsed else 120.0)
    st.session_state.setdefault("calories", int(parsed.calorie_target) if parsed else 2000)
    st.session_state.setdefault("protein", int(parsed.protein_target) if parsed else 60)
    st.session_state.setdefault("prep", int(parsed.max_prep_minutes) if parsed else 45)
    st.session_state.setdefault("preferences", list(parsed.preferences) if parsed else [])
    st.session_state.setdefault("allergies", list(parsed.allergies) if parsed else [])
    with st.sidebar:
        st.header("需求输入")
        people = st.number_input("用餐人数", 1, 10, key="people")
        days = st.slider("规划天数", 1, 7, key="days")
        budget = st.number_input("预算（元）", 1.0, 100000.0, step=10.0, key="budget")
        calories = st.number_input("每日人均热量目标（kcal）", 500, 6000, step=100, key="calories")
        protein = st.number_input("每日人均蛋白质目标（g）", 10, 300, step=5, key="protein")
        prep = st.number_input("每餐最多准备时间（分钟）", 1, 480, key="prep")
        preference_options = ["素食", "纯素", "高蛋白", "低脂", "清淡", "少油", "不辣", "快手", "中式", "西式", "日式", "喜欢鸡肉", "喜欢牛肉"]
        if parsed:
            preference_options += [x for x in parsed.preferences if x not in preference_options]
        allergy_options = ["牛肉", "鸡肉", "海鲜", "乳制品", "鸡蛋", "麸质", "鱼类", "甲壳类", "大豆", "坚果"]
        if parsed:
            allergy_options += [x for x in parsed.allergies if x not in allergy_options]
        preferences = st.multiselect("偏好", preference_options, key="preferences")
        allergies = st.multiselect("过敏/忌口（硬约束）", allergy_options, key="allergies")
        image = st.file_uploader("可选：上传菜品图片（演示按文件名匹配）", type=["png", "jpg", "jpeg"])
        offline = st.checkbox("离线菜品规划（不调用模型）", value=provider.name == "Mock/离线")
        run = st.button("确认并生成膳食方案", type="primary", use_container_width=True, disabled=changed_text)
    profile = UserProfile(int(people), int(days), list(preferences), list(allergies), float(budget), float(calories), float(protein), int(prep))
    fingerprint = (asdict(profile), offline)
    if st.session_state.get("plan_fingerprint") != fingerprint:
        st.session_state.pop("plan_result", None)
    if run:
        temp_path = None
        if image:
            import tempfile
            suffix = "." + image.name.split(".")[-1]
            f = tempfile.NamedTemporaryFile(delete=False, suffix=suffix)
            f.write(image.getbuffer()); f.close(); temp_path = f.name
        try:
            with st.spinner("正在筛选食材、生成菜品并审核，模型方案最多修订一次…"):
                result = plan_meals(profile, temp_path, provider=provider, use_llm=not offline)
            st.session_state["plan_result"] = result
            st.session_state["plan_fingerprint"] = fingerprint
        except (LLMError, ValueError) as exc:
            st.session_state.pop("plan_result", None)
            st.error(str(exc))
        finally:
            if temp_path:
                import os
                os.unlink(temp_path)
    if "plan_result" in st.session_state and not changed_text:
        _render_result(st.session_state["plan_result"])


if __name__ == "__main__":
    import os
    if os.getenv("FOOD_AGENT_LEGACY_UI") == "1":
        main()
    else:
        from food_agent.chat_ui import main as chat_main
        chat_main()
