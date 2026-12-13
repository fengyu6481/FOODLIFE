from datetime import date
import math
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator
from food_agent.domain import Settings, Member, Message

class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

class Credentials(Record):
    username: str = Field(pattern=r"^[A-Za-z0-9_]{3,32}$")
    password: str = Field(min_length=10, max_length=128)

class Profile(Record):
    nickname: str = Field(default="食事体验官", max_length=40)
    avatar: str = Field(default="🍊", max_length=10)
    members: list[Member] = Field(default_factory=lambda: [Member(id="member-1", name="我")], min_length=1, max_length=10)
    settings: Settings = Field(default_factory=lambda: Settings(people=1))

class PlanRequest(Record):
    text: str = Field(default="按照当前参数生成菜单", max_length=4000)
    settings: Settings
    settings_patch: dict | None = None
    selected_member_ids: list[str] | None = Field(default=None, max_length=10)
    conversation_id: str | None = None
    assistant_history: list[Message] = Field(default_factory=list, max_length=40)
    assistant: bool = False
    offline: bool = False
    command: Literal["plan", "replace", "question", "undo"] = "plan"

class Amount(Record):
    ingredient_id: str
    quantity: float = Field(gt=0, le=10000)
    unit: Literal["g", "ml"] | None = None

    @model_validator(mode="after")
    def positive_finite(self):
        if not math.isfinite(self.quantity):
            raise ValueError("份量必须是有限值")
        return self

class Estimate(Record):
    items: list[Amount] = Field(min_length=1, max_length=40)
    analysis_id: str | None = None
    cooking: str = Field(default="未说明烹饪方式", max_length=200)

class FoodLog(Record):
    title: str = Field(min_length=1, max_length=100)
    date: date
    meal_type: Literal["早餐", "午餐", "晚餐", "加餐"]
    items: list[Amount] = Field(default_factory=list, max_length=40)
    analysis_id: str | None = None
    image_estimate_id: str | None = None
    request_id: str | None = Field(default=None, min_length=8, max_length=100)

    @model_validator(mode='after')
    def input_source(self):
        if self.image_estimate_id:
            if self.items or self.analysis_id:
                raise ValueError('照片快照与手动食材不能同时提交')
            if not self.request_id:
                raise ValueError('照片记录需要防重请求ID')
        elif not self.items:
            raise ValueError('请提供食材或照片估算记录')
        return self

class Inventory(Record):
    ingredient_id: str
    quantity: float = Field(gt=0, le=100000)
    expires: date | None = None
    unit: Literal["g", "ml"] | None = None

class Fitness(Record):
    goal: Literal["维持", "减脂", "增肌"] = "维持"
    weight: float = Field(default=65, ge=30, le=250)
    calories: float = Field(default=2000, ge=1200, le=5000)
    protein: float = Field(default=100, ge=30, le=250)
    training_days: list[int] = Field(default_factory=list, max_length=7)


class JournalPlanRequest(Record):
    conversation_id: str
    revision_id: str
    start_date: date


class PlannedFoodLog(FoodLog):
    items: list[Amount] = Field(min_length=1, max_length=40)
    meal_id: str
    member_id: str
