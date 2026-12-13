"""Versioned contracts; menu numbers are computed from facts or labeled estimates."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator


def uid() -> str:
    return uuid4().hex


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, validate_assignment=True)


class Settings(Record):
    people: int = Field(default=2, ge=1, le=10)
    days: int = Field(default=1, ge=1, le=7)
    budget: float = Field(default=120, gt=0, le=100000)
    max_prep_minutes: int = Field(default=45, ge=1, le=480)
    preferences: list[str] = Field(default_factory=list)
    allergies: list[str] = Field(default_factory=list)
    calorie_target: float | None = Field(default=None, ge=500, le=6000)
    protein_target: float | None = Field(default=None, ge=10, le=300)


class Member(Record):
    id: str = Field(default_factory=uid)
    name: str
    age: int | None = Field(default=None, ge=0, le=120)
    background: list[str] = Field(default_factory=list)
    allergies: list[str] = Field(default_factory=list)
    calorie_target: float | None = Field(default=None, ge=100, le=6000)
    protein_target: float | None = Field(default=None, ge=1, le=300)


class Requirement(Record):
    id: str = Field(default_factory=uid)
    original: str
    interpretation: str
    member_ids: list[str] = Field(default_factory=list)
    start_day: int = Field(default=1, ge=1, le=7)
    end_day: int = Field(default=7, ge=1, le=7)
    source_message: str = ""
    status: Literal["confirmed", "needs_clarification"] = "confirmed"
    check: Literal["programmatic", "semantic", "unverified"] = "unverified"
    rule: Literal["warm", "exclude", "background", "other"] = "other"
    value: str = ""

    @model_validator(mode="after")
    def ordered_days(self):
        if self.end_day < self.start_day:
            raise ValueError("要求的结束日期早于开始日期")
        return self


class Portion(Record):
    member_id: str
    ingredients: dict[str, float]
    preparation: str = ""


class Dish(Record):
    id: str = Field(default_factory=uid)
    name: str = Field(min_length=2, max_length=100)
    role: Literal["主食", "主菜", "配菜", "汤", "饮品", "其他"] = "主菜"
    portions: list[Portion] = Field(min_length=1, max_length=10)
    steps: list[str] = Field(min_length=1, max_length=15)
    prep_minutes: int = Field(ge=1, le=480)
    serving_temperature: Literal["warm", "cold", "ambient", "unknown"] = "unknown"
    evidence_ids: list[str] = Field(default_factory=list)


class Meal(Record):
    id: str = Field(default_factory=uid)
    day: int = Field(ge=1, le=7)
    meal_type: Literal["早餐", "午餐", "晚餐"]
    dishes: list[Dish] = Field(min_length=1, max_length=6)


class EvidenceRecord(Record):
    id: str
    title: str
    url: str = ""
    passage: str
    retrieved_at: str = Field(default_factory=now)
    published_at: str | None = None
    kind: Literal["local", "web", "demo"] = "local"
    full_text: bool = True
    score: float = 0
    source_version: str = ""
    license_note: str = "仅保存引用片段及来源，全文权利归原作者"
    content_kind: str = ""
    evidence_image: str = ""
    document_id: str = ""
    source_org: str = ""
    target_population: str = ""
    topics: list[str] = Field(default_factory=list)
    age_range: str = ""
    exclusions: str = ""
    section: str | None = None
    status: str = ""


class Audit(Record):
    hard_errors: list[str] = Field(default_factory=list)
    nutrition: list[str] = Field(default_factory=list)
    special: list[str] = Field(default_factory=list)
    evidence: list[str] = Field(default_factory=list)
    data: list[str] = Field(default_factory=list)
    total_cost: float | None = 0
    shopping: list[dict] = Field(default_factory=list)
    member_daily: dict[str, dict[str, list[float | None]]] = Field(default_factory=dict)
    meal_nutrition: dict[str, dict[str, list[float | None]]] = Field(default_factory=dict)
    dish_nutrition: dict[str, dict[str, list[float | None]]] = Field(default_factory=dict)

    @property
    def passed(self) -> bool:
        return not self.hard_errors


class PlanRevision(Record):
    id: str = Field(default_factory=uid)
    parent_id: str | None = None
    created_at: str = Field(default_factory=now)
    request: str
    target_dish_id: str | None = None
    meals: list[Meal]
    audit: Audit
    evidence: list[EvidenceRecord] = Field(default_factory=list)
    context_snapshot: dict = Field(default_factory=dict)
    source: str = ""


class Message(Record):
    id: str = Field(default_factory=uid)
    role: Literal["user", "assistant"]
    content: str
    created_at: str = Field(default_factory=now)
    revision_id: str | None = None
    attachments: list[str] = Field(default_factory=list)


class PlanningContext(Record):
    schema_version: int = 1
    selected_member_ids: list[str] | None = None
    settings: Settings = Field(default_factory=Settings)
    members: list[Member] = Field(default_factory=lambda: [Member(id="member-1", name="成员1"), Member(id="member-2", name="成员2")])
    requirements: list[Requirement] = Field(default_factory=list)
    pending_questions: list[str] = Field(default_factory=list)
    pending_action: dict | None = None
    image_candidates: list[dict] = Field(default_factory=list)
    confirmed_images: list[dict] = Field(default_factory=list)
    messages: list[Message] = Field(default_factory=list)
    assistant_messages: list[Message] = Field(default_factory=list)
    revisions: list[PlanRevision] = Field(default_factory=list)
    current_revision_id: str | None = None
    trace: list[str] = Field(default_factory=list)
    planning_assumptions: list[str] = Field(default_factory=list)

    def current(self) -> PlanRevision | None:
        return next((r for r in self.revisions if r.id == self.current_revision_id), None)


class MemberUpdate(Record):
    id: str
    name: str | None = None
    age: int | None = Field(default=None, ge=0, le=120)
    background: list[str] | None = None
    allergies: list[str] | None = None
    calorie_target: float | None = Field(default=None, ge=100, le=6000)
    protein_target: float | None = Field(default=None, ge=1, le=300)


class Decision(Record):
    intent: Literal["update", "clarify", "plan", "replace", "question", "image", "undo"]
    settings_patch: dict = Field(default_factory=dict)
    member_updates: list[MemberUpdate] = Field(default_factory=list)
    requirements: list[Requirement] = Field(default_factory=list)
    resolve_requirement_ids: list[str] = Field(default_factory=list)
    remove_requirement_ids: list[str] = Field(default_factory=list)
    questions: list[str] = Field(default_factory=list)
    questions_resolved: bool = False
    remove_member_ids: list[str] = Field(default_factory=list)
    proceed_with_assumptions: bool = False
    assumptions: list[str] = Field(default_factory=list)
    target_dish_id: str | None = None
    target_name: str | None = None
    target_day: int | None = Field(default=None, ge=1, le=7)
    target_meal: Literal["早餐", "午餐", "晚餐"] | None = None
    confirmed_images: list[dict] = Field(default_factory=list)
    needs_web: bool = False
    reply: str = ""


class MenuProposal(Record):
    meals: list[Meal] = Field(min_length=3, max_length=21)


class IngredientSelection(Record):
    ingredient_ids: list[str] = Field(min_length=1, max_length=100)


class ReplacementProposal(Record):
    dish: Dish


class RequirementReview(Record):
    requirement_id: str
    verdict: Literal["considered", "uncertain", "conflict"]
    explanation: str
    dish_ids: list[str] = Field(default_factory=list)
    evidence_ids: list[str] = Field(default_factory=list)


class SemanticReview(Record):
    requirements: list[RequirementReview]
    request: RequirementReview


class PlanExplanation(Record):
    overview: str
    notes: list[str] = Field(default_factory=list, max_length=5)


class TurnResult(Record):
    reply: str
    revision_id: str | None = None
    status: Literal["answered", "clarify", "committed", "rejected", "error"] = "answered"
    trace: list[str] = Field(default_factory=list)
    elapsed_seconds: float = 0
    usage: dict = Field(default_factory=dict)
