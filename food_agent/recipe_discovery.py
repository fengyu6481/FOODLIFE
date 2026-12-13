"""Search-assisted recipes and explicit food identities beyond the fixed catalogue."""
from __future__ import annotations

import hashlib
import json
import time
import re
from urllib.parse import urlsplit, urlunsplit
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .domain import EvidenceRecord
from .ingredients import Ingredient


class Contract(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)


class DishPlacement(Contract):
    name: str = Field(min_length=2,max_length=80)
    day: int | None = Field(default=None,ge=1,le=7)
    meal_type: Literal['早餐','午餐','晚餐'] | None = None


class RequestedDishes(Contract):
    names: list[str] = Field(default_factory=list, max_length=8)
    ingredient_names: list[str] = Field(default_factory=list, max_length=8)
    placements: list[DishPlacement] = Field(default_factory=list,max_length=16)


class FoodIdentity(Contract):
    reference_id: str = Field(default='', max_length=100)
    name: str = Field(min_length=1, max_length=60)
    state: Literal['raw', 'cooked', 'dried', 'processed', 'frozen', 'fresh']
    category: Literal['谷物', '薯类', '肉类', '水产', '蛋奶', '豆制品', '蔬菜', '菌藻', '水果', '调料', '坚果', '烘焙', '干货', '饮品']
    unit: Literal['g', 'ml'] = 'g'
    allergens: list[str] = Field(default_factory=list, max_length=16)
    identity_basis: str = Field(min_length=5, max_length=600)
    ordinary_food: bool
    identity_certain: bool


class RecipeItem(Contract):
    ingredient_id: str = Field(min_length=1, max_length=100)
    amount: float = Field(gt=0, le=10000)
    unit: Literal['g', 'ml']


class DiscoveredRecipe(Contract):
    name: str = Field(min_length=2, max_length=80)
    servings: float = Field(gt=0, le=20)
    ingredients: list[RecipeItem] = Field(min_length=1, max_length=35)
    steps: list[str] = Field(min_length=1, max_length=15)
    prep_minutes: int = Field(ge=1, le=480)
    new_foods: list[FoodIdentity] = Field(default_factory=list, max_length=20)
    source_urls: list[str] = Field(default_factory=list, max_length=8)
    source_evidence_ids: list[str] = Field(default_factory=list, max_length=8)
    method: str = Field(min_length=5, max_length=1000)


def dynamic_food(identity, version):
    """Stable identity includes state and unit; nutrition always starts unknown."""
    if not identity.ordinary_food or not identity.identity_certain:
        raise ValueError('新食材不是可明确识别的普通食品：'+identity.name)
    key = 'extra-' + hashlib.sha256(f'{identity.name}|{identity.state}|{identity.unit}'.encode()).hexdigest()[:20]
    # Composite foods keep declared possible allergens. Never infer absence.
    tags = set(identity.allergens)
    canonical_tags = {'头足类': '软体动物', '小麦': '麸质', '小麦/麸质': '麸质',
                      '蛋类': '鸡蛋', '蛋': '鸡蛋', '乳': '乳制品', '鱼': '鱼类', '虾': '甲壳类'}
    tags = {canonical_tags.get(t, t) for t in tags}
    name = identity.name
    for words, tag in [(('虾', '蟹'), '甲壳类'), (('贝', '蛤', '蚝', '蛎'), '贝类'),
                       (('麦', '面', '馍', '饺', '馄饨'), '麸质'), (('奶', '乳', '酪'), '乳制品'),
                       (('花生',), '花生'), (('芝麻',), '芝麻'), (('豆腐', '味噌', '黄豆', '大豆', '毛豆', '豆油', '豆浆', '酱油'), '大豆')]:
        if any(word in name for word in words):
            tags.add(tag)
    if identity.category == '蛋奶' and '蛋' in name:
        tags.add('鸡蛋')
    if identity.category == '坚果' and not any(w in name for w in ('芝麻','葵花','南瓜子')):
        tags.add('坚果')
    if identity.category == '水产':
        tags.add('海鲜')
        if any(word in name for word in ('鱿鱼', '墨鱼', '章鱼', '八爪鱼')):
            tags.add('软体动物')
        if not tags.intersection({'甲壳类', '贝类', '软体动物'}):
            tags.add('鱼类')
    group = ('主食' if identity.category in ('谷物', '薯类', '烘焙') else
             '蛋白质' if identity.category in ('肉类', '水产', '豆制品') else
             '蔬菜' if identity.category in ('蔬菜', '菌藻') else identity.category)
    return Ingredient(key, group, None, 'kg' if identity.unit == 'g' else 'L', (None,)*4,
        tuple(sorted(tags)), source='模型整理食材身份（非权威核验）；'+identity.identity_basis,
        name=name, status='estimated', category=identity.category, data_version=version, nutrition_ready=False)


def _canonical_url(value):
    """Normalize harmless URL spelling differences without accepting another site/path."""
    parts = urlsplit(value.strip())
    if not parts.scheme or not parts.netloc:
        return value.strip()
    # Fragments are page-local navigation and are not part of the retrieved source.
    def normalize_escape(match):
        char = chr(int(match.group()[1:], 16))
        return char if char.isascii() and (char.isalnum() or char in '-._~') else match.group().upper()
    path = re.sub(r'%[0-9a-fA-F]{2}', normalize_escape, parts.path or '/')
    query = re.sub(r'%[0-9a-fA-F]{2}', normalize_escape, parts.query)
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, query, ''))


def validate_recipe(recipe, foods, evidence):
    by_id = {e.id: e.url for e in evidence if e.kind == 'web' and e.url}
    if set(recipe.source_evidence_ids) - by_id.keys():
        raise ValueError('库外菜谱引用了未检索的来源证据ID')
    urls = {_canonical_url(e.url) for e in evidence if e.kind == 'web' and e.url}
    source_map = {_canonical_url(e.url): e.url for e in evidence if e.kind == 'web' and e.url}
    unknown = {_canonical_url(url) for url in recipe.source_urls} - urls
    if unknown:
        raise ValueError('库外菜谱引用了未检索的来源')
    # Persist the exact retrieved spelling so downstream audit can bind evidence.
    recipe.source_urls = list(dict.fromkeys([source_map[_canonical_url(url)] for url in recipe.source_urls]
        + [by_id[eid] for eid in recipe.source_evidence_ids]))
    seen = set()
    for item in recipe.ingredients:
        if item.ingredient_id not in foods:
            raise ValueError('库外菜谱引用未定义食材：'+item.ingredient_id)
        if item.ingredient_id in seen:
            raise ValueError('库外菜谱重复配料：'+item.ingredient_id)
        expected = foods[item.ingredient_id].amount_unit
        if item.unit != expected:
            raise ValueError(f'库外菜谱单位不一致：{item.ingredient_id} 应为 {expected}，收到 {item.unit}；保持该食材基准并换算或重新估计用量')
        seen.add(item.ingredient_id)


def materialize_recipe(recipe, foods, version, evidence):
    additions = {}
    for identity in recipe.new_foods:
        food = dynamic_food(identity, version)
        if food.id not in foods and any(identity.name in {i.id, i.name, *i.aliases} for i in foods.values()):
            raise ValueError('新食材与现有记录同名，须使用原ID或澄清状态：'+identity.name)
        if identity.name in additions:
            raise ValueError('库外菜谱存在重复食材身份')
        additions[identity.name] = foods.get(food.id, food)
        if identity.reference_id:
            if identity.reference_id in foods or identity.reference_id in additions and additions[identity.reference_id].id != food.id:
                raise ValueError('新食材引用ID与已有食材冲突')
            additions[identity.reference_id] = foods.get(food.id, food)
    working = {**foods, **{i.id: i for i in additions.values()}}
    for item in recipe.ingredients:
        if item.ingredient_id in additions:
            item.ingredient_id = additions[item.ingredient_id].id
    # The same ingredient may be allocated to marinade and cooking separately.
    # Sum only identical canonical IDs and units; never convert an unknown unit.
    combined = {}
    for item in recipe.ingredients:
        key = (item.ingredient_id, item.unit)
        if key in combined:
            combined[key] = RecipeItem(ingredient_id=item.ingredient_id,
                amount=combined[key].amount+item.amount, unit=item.unit)
        else:
            combined[key] = item.model_copy()
    recipe.ingredients = list(combined.values())
    validate_recipe(recipe, working, evidence)
    return {i.id: i for i in additions.values()}


def discover(provider, evidence_provider, repository, context, text):
    """Return reusable recipe hints; only generic dish names go to web search."""
    if not hasattr(provider, 'structured'):
        return [], [], []
    requested = provider.structured('requested_dishes', {'request': text,
        'requirements': [r.original for r in context.requirements]}, RequestedDishes)
    requested_names = list(dict.fromkeys([*requested.names, *requested.ingredient_names]))
    if not requested_names:
        return [], [], []
    from .food_database import FoodCatalog, demo_mode
    local_recipes = [] if demo_mode() else FoodCatalog().records('recipes')
    foods = {i.id: i for i in repository.all()}
    version = next(iter(foods.values())).data_version if foods else 'unknown'
    hints, evidence, notes = [], [], []
    for name in requested_names:
        local = next((r for r in local_recipes if r['name'] == name and r.get('planning_ready')
            and all(i['ingredient_id'] in foods and foods[i['ingredient_id']].planning_ready for i in r['ingredients'])), None)
        if local:
            hints.append({**local,'requested_name':name})
            continue
        key = 'recipe-discovery-v2-' + hashlib.sha256((name+version).encode()).hexdigest()
        cached = repository.store.cached(key)
        if cached and time.time()-cached['time'] < 86400*7:
            recipe = DiscoveredRecipe.model_validate(cached['recipe'])
            found = [EvidenceRecord.model_validate(e) for e in cached['evidence']]
        else:
            try:
                found = evidence_provider.retrieve(name+' 家常做法 配料 克 用量', explicit_web=True, health=False)
            except Exception:
                found = []
            found = [e.model_copy(update={'passage': e.passage[:1800], 'full_text': False})
                     for e in found if e.kind == 'web'][:3]
            recipe = provider.structured('recipe_discovery', {'dish_name': name,
                'allowed_source_urls': [e.url for e in found if e.url],
                'existing_foods': [{'id': i.id, 'name': i.name or i.id, 'unit': i.amount_unit,
                    'aliases': i.aliases, 'available': i.planning_ready} for i in foods.values()],
                'evidence': [e.model_dump() for e in found]}, DiscoveredRecipe)
        try:
            additions = materialize_recipe(recipe, foods, version, found)
        except ValueError as exc:
            # Repair explicit ID/unit mistakes; never silently fuzzy-bind foods.
            recipe = provider.structured('recipe_discovery', {'dish_name': name,
                'previous_recipe': recipe.model_dump(), 'validation_error': str(exc),
                'allowed_source_urls': [e.url for e in found if e.url],
                'existing_foods': [{'id':i.id,'name':i.name or i.id,'unit':i.amount_unit,'available':i.planning_ready} for i in foods.values()],
                'evidence':[e.model_dump() for e in found]}, DiscoveredRecipe)
            additions = materialize_recipe(recipe, foods, version, found)
        repository.overrides.update(additions)
        foods.update(additions)
        repository.store.cache(key, {'time': time.time(), 'recipe': recipe.model_dump(),
            'evidence': [e.model_dump() for e in found]})
        eid = 'recipe-'+hashlib.sha256((name+recipe.method).encode()).hexdigest()[:16]
        passage = recipe.model_dump_json()
        record = EvidenceRecord(id=eid, title=name+'：搜索辅助配方/模型整理', passage=passage,
            status='estimated', content_kind='generated_recipe', full_text=False)
        evidence.extend([*found, record])
        hints.append({**recipe.model_dump(), 'evidence_id': eid, 'requested_name': name,
                      'required_ingredient_ids': sorted(additions)})
        notes.append(name+'：'+('检索辅助配方' if recipe.source_urls else '模型经验配方（未获匹配网页）')+'；'+recipe.method)
    for hint in hints:
        hint['requested_placements'] = [p.model_dump() for p in requested.placements if p.name==hint['requested_name']]
    repository.recipe_hints = hints
    return hints, list({e.id: e for e in evidence}.values()), notes


def audit_requested_recipes(meals, hints):
    """Verify explicit named dishes and their day/slot; model review is additional."""
    errors=[]
    for hint in hints:
        name=hint['requested_name']
        placements=hint.get('requested_placements') or [dict(day=None,meal_type=None)]
        for placement in placements:
            matches=[m for m in meals if (placement.get('day') is None or m.day==placement['day'])
                     and (not placement.get('meal_type') or m.meal_type==placement['meal_type'])]
            if not any(name in d.name for m in matches for d in m.dishes):
                location=(f"第{placement['day']}天" if placement.get('day') else '')+(placement.get('meal_type') or '菜单')
                errors.append(f'明确点菜要求未落实：{location}应安排{name}（仅提及或换成其他菜不算完成）。')
            else:
                # Existing snapshot identities are reusable candidates, not new
                # mandatory additions. Otherwise an optional old garnish blocks
                # a valid adapted recipe merely because its ID starts extra-.
                required = set(hint.get('required_ingredient_ids',
                    [i['ingredient_id'] for i in hint.get('ingredients', [])
                     if i['ingredient_id'].startswith('extra-')]))
                for dish in [d for m in matches for d in m.dishes if name in d.name]:
                    used = {key for p in dish.portions for key, amount in p.ingredients.items() if amount > 0}
                    missing = required - used
                    if missing:
                        errors.append(f'指定菜品{name}缺少已确认的新食材定量：'+','.join(sorted(missing))+'；必须计入配料、营养和成本，不能仅写在步骤里。')
    return errors
