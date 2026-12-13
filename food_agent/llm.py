from __future__ import annotations

import json
import os
import re
from dataclasses import asdict
from typing import Protocol

from pydantic import ValidationError

from .models import ParsedUserRequest, UserProfile


SYSTEM_PROMPT = """你是饮食规划需求解析器。将用户描述提取为 JSON 对象，只允许以下字段：
people (1-10整数), days (1-7整数), budget (正数人民币), preferences (字符串数组),
allergies (字符串数组), calorie_target (每日人均kcal), protein_target (每日人均克),
max_prep_minutes (每餐分钟)。未提及的字段不要猜测，省略即可。过敏与忌口必须原样保留，
不得弱化或删除。不要生成菜谱、营养事实或解释，只返回 JSON。"""


class LLMError(RuntimeError):
    """A safe, user-facing model integration error."""


class LLMProvider(Protocol):
    name: str

    def parse_user_request(self, text: str) -> UserProfile: ...

    def generate_menu(self, profile: UserProfile, ingredients: list[dict], feedback: list[str] | None = None) -> str | dict: ...


def _decode_profile(content: str) -> UserProfile:
    raw = content.strip()
    fenced = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", raw, flags=re.IGNORECASE | re.DOTALL)
    if fenced:
        raw = fenced.group(1)
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise LLMError("模型返回内容不是有效 JSON，请重试或改用表单输入。") from exc
    if not isinstance(payload, dict):
        raise LLMError("模型返回的需求必须是 JSON 对象，请重试或改用表单输入。")
    try:
        return ParsedUserRequest.model_validate(payload).to_profile()
    except ValidationError as exc:
        details = "; ".join(f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors())
        raise LLMError(f"需求字段超出允许范围或格式错误：{details}") from exc


class DeepSeekProvider:
    name = "DeepSeek API"

    def __init__(self, api_key: str | None = None, base_url: str | None = None,
                 model: str | None = None, timeout: float = 20.0) -> None:
        self.api_key = api_key or os.getenv("DEEPSEEK_API_KEY", "").strip()
        self.base_url = base_url or os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
        self.model = model or os.getenv("DEEPSEEK_MODEL", "deepseek-flash")
        self.timeout = timeout

    def _complete(self, system: str, text: str, menu: bool = False) -> str:
        if not self.api_key:
            raise LLMError("未配置 DEEPSEEK_API_KEY。请设置环境变量，或继续使用侧边栏表单。")
        if not text.strip():
            raise LLMError("请输入饮食需求后再解析。")
        try:
            from openai import OpenAI
        except ImportError as exc:  # pragma: no cover - depends on environment
            raise LLMError("缺少 OpenAI 兼容客户端，请运行 pip install -r requirements.txt。") from exc
        try:
            client = OpenAI(api_key=self.api_key, base_url=self.base_url, timeout=self.timeout, max_retries=2)
            response = client.chat.completions.create(
                model=self.model,
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": text},
                ],
                response_format={"type": "json_object"},
                temperature=0,
                timeout=max(self.timeout, 60) if menu else self.timeout,
            )
            content = response.choices[0].message.content or ""
        except Exception as exc:
            # Avoid echoing SDK exception details: they can include request metadata.
            raise LLMError("调用 DeepSeek 失败或超时，请检查网络和配置，或继续使用侧边栏表单。") from exc
        return content

    def parse_user_request(self, text: str) -> UserProfile:
        return _decode_profile(self._complete(SYSTEM_PROMPT, text))

    def generate_menu(self, profile, ingredients, feedback=None):
        prompt = """你是食材优先的膳食规划师。仅使用批准食材的 id，安排完整的多天三餐。
预算是全部人数、全部天数的总预算。食材数量是每日每餐每人份的 g 或 ml（依食材用量单位）。
每餐可组合主食、主菜和配菜，写在一个 name 和 steps 中。包含所有用油、盐等调味品；
禁止引用未批准的食材或调味品。考虑口味、菜系、营养、时间、成本和跨天多样性。
不能每天重复相同三餐，复用食材时改变搭配和真实做法。所有用量以生的可食部分计，
干谷物按干重，不得把熟饭重量作为生米重量。营养与费用由程序核算，禁止生成这些字段。
只返回 JSON：{"meals":[{"day":1,"meal_type":"早餐","name":"菜品组合名称",
"cuisine":"中式","ingredients":{"食材id":100},"prep_minutes":20,
"steps":["实际制作步骤"]}]}。每个 day 必须各有一条早餐、午餐、晚餐。
步骤须具体合理，将禽肉、蛋等彻底加热；不要仅更改菜名假装改变做法。
若收到审核问题，重新生成完整方案，保留全部约束，不省略餐次。"""
        request = json.dumps({"需求": asdict(profile), "批准食材": ingredients,
                              "上次审核问题": feedback or []}, ensure_ascii=False)
        return self._complete(prompt, request, menu=True)


class MockLLMProvider:
    """Deterministic, network-free provider for tests and offline demonstrations."""

    name = "Mock/离线"

    def __init__(self, response: str | dict | UserProfile | None = None, menu_response=None) -> None:
        self.response = response
        self.menu_response = menu_response

    def generate_menu(self, profile, ingredients, feedback=None):
        if self.menu_response is None:
            raise LLMError("Mock 未配置菜品输出，使用离线食材组合规划。")
        return self.menu_response(profile, ingredients, feedback) if callable(self.menu_response) else self.menu_response

    def parse_user_request(self, text: str) -> UserProfile:
        if not text.strip():
            raise LLMError("请输入饮食需求后再解析。")
        response = self.response
        if response is None:
            # Keep mock behavior explicit; it does not pretend to understand arbitrary text.
            raise LLMError("Mock/离线模式不解析自由文本，请使用侧边栏表单。")
        if isinstance(response, UserProfile):
            return ParsedUserRequest.model_validate(response.__dict__).to_profile()
        if isinstance(response, dict):
            response = json.dumps(response, ensure_ascii=False)
        return _decode_profile(response)


def configured_provider() -> LLMProvider:
    """Select DeepSeek only when configured; otherwise report offline mode."""
    if os.getenv("DEEPSEEK_API_KEY", "").strip():
        return DeepSeekProvider()
    return MockLLMProvider()
