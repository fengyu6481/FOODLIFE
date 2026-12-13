from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field


@dataclass(frozen=True)
class DishCandidate:
    name: str
    confidence: float
    alternatives: List[str] = field(default_factory=list)
    source: str = "local-fallback"


@dataclass(frozen=True)
class Evidence:
    source: str
    passage: str
    score: float


@dataclass(frozen=True)
class Recipe:
    name: str
    meal_type: str
    cuisine: str
    ingredients: Dict[str, float]
    calories: float | None
    protein_g: float | None
    carbs_g: float | None
    fat_g: float | None
    allergens: List[str] = field(default_factory=list)
    tags: List[str] = field(default_factory=list)
    prep_minutes: int = 20
    steps: List[str] = field(default_factory=list)
    source: str = "local-demo"


@dataclass(frozen=True)
class UserProfile:
    people: int = 2
    days: int = 1
    preferences: List[str] = field(default_factory=list)
    allergies: List[str] = field(default_factory=list)
    budget: float = 120.0
    calorie_target: float = 2000.0
    protein_target: float = 60.0
    max_prep_minutes: int = 45


class ParsedUserRequest(BaseModel):
    """Validated fields extracted from a natural-language meal request."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    people: int = Field(default=2, ge=1, le=10)
    days: int = Field(default=1, ge=1, le=7)
    preferences: List[str] = Field(default_factory=list)
    allergies: List[str] = Field(default_factory=list)
    budget: float = Field(default=120.0, gt=0, le=100_000)
    calorie_target: float = Field(default=2000.0, ge=500, le=6000)
    protein_target: float = Field(default=60.0, ge=10, le=300)
    max_prep_minutes: int = Field(default=45, ge=1, le=480)

    def to_profile(self) -> UserProfile:
        return UserProfile(**self.model_dump())


@dataclass
class PlannedMeal:
    day: int
    meal_type: str
    recipe: Recipe
    servings: int
    evidence: List[Evidence] = field(default_factory=list)

    @property
    def cost_estimate(self) -> float:
        from .ingredients import LocalIngredientRepository
        catalog = {i.id: i for i in LocalIngredientRepository().all()}
        return round(sum(catalog[name].cost(amount) for name, amount in self.recipe.ingredients.items()) * self.servings, 2)


@dataclass
class ShoppingItem:
    ingredient: str
    quantity: float
    unit: str
    category: str
    unit_price: float | None
    estimated_cost: float | None


@dataclass
class VerificationReport:
    passed: bool
    allergy_violations: List[str] = field(default_factory=list)
    budget_exceeded: bool = False
    nutrition_warnings: List[str] = field(default_factory=list)
    uncertainty_warnings: List[str] = field(default_factory=list)
    evidence_support_rate: float | None = None
    messages: List[str] = field(default_factory=list)


@dataclass
class PlanResult:
    meals: List[PlannedMeal]
    shopping_list: List[ShoppingItem]
    evidence: List[Evidence]
    verification: VerificationReport
    dish_candidates: List[DishCandidate] = field(default_factory=list)
    trace: List[str] = field(default_factory=list)
    ingredient_plan: List[Dict[str, Any]] = field(default_factory=list)
    planning_source: str = "离线食材规划"

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)
