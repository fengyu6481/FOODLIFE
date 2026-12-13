"""Request-scoped estimates: local facts win, search precedes model estimates."""
from dataclasses import replace
import hashlib
import json
import time

from pydantic import BaseModel, ConfigDict, Field


class Supplement(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    ingredient_id: str
    kcal: float | None = Field(default=None, ge=0, le=1000)
    protein: float | None = Field(default=None, ge=0, le=100)
    carbs: float | None = Field(default=None, ge=0, le=100)
    fat: float | None = Field(default=None, ge=0, le=100)
    sodium_mg: float | None = Field(default=None, ge=0, le=45000)
    price: float | None = Field(default=None, gt=0, le=10000)
    basis: str = Field(min_length=3, max_length=1000)
    source_urls: list[str] = Field(default_factory=list, max_length=8)


class Supplements(BaseModel):
    model_config = ConfigDict(extra='forbid')
    items: list[Supplement] = Field(max_length=60)


def enrich(provider, evidence_provider, repository, selected, evidence):
    """Cover all actual foods in bounded batches, including plans over 60 foods."""
    result, records, notes = dict(selected), list(evidence), []
    foods = list(selected.values())
    for offset in range(0, len(foods), 12):
        batch = {i.id: i for i in foods[offset:offset+12]}
        updated, records, batch_notes = _enrich_batch(provider, evidence_provider, repository, batch, records)
        result.update(updated)
        notes.extend(batch_notes)
    return result, records, notes


def _enrich_batch(provider, evidence_provider, repository, selected, evidence):
    """Never overwrite official values or persist estimates as verified facts.

    Scope is actual foods, not user health data. Search each identity separately;
    never estimate identities or allergen exemptions.
    """
    missing = [i for i in selected.values() if i.price is None or any(v is None for v in i.nutrition) or i.sodium_mg is None]
    if not missing or not hasattr(provider, 'structured') or not hasattr(repository, 'overrides'):
        return selected, evidence, []
    missing = missing[:60]
    payload = [{'id': i.id, 'name': i.name or i.id, 'amount_unit': i.amount_unit,
                'price_unit': i.unit, 'nutrition': dict(zip(('kcal', 'protein', 'carbs', 'fat'), i.nutrition)), 'price': i.price,
                'missing_fields': [key for key, value in zip(('kcal', 'protein', 'carbs', 'fat', 'sodium_mg', 'price'),
                    (*i.nutrition, i.sodium_mg, i.price)) if value is None],
                'sodium_mg': i.sodium_mg, 'local_source': i.source} for i in missing]
    key = 'food-enrichment-' + hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    cached = repository.store.cached(key)
    extra = []
    if cached and time.time() - cached.get('estimated_at', 0) < 86400:
        response = Supplements.model_validate(cached['response'])
        from .domain import EvidenceRecord
        extra = [EvidenceRecord.model_validate(r) for r in cached['evidence']]
        timestamp = cached['estimated_at']
    else:
        for item in missing:
            query = f'"{item.name or item.id}" 食品 每100{item.amount_unit} 营养 人民币 每公斤 零售价格'
            try:
                found = evidence_provider.retrieve(query, explicit_web=True, health=False)
            except Exception:
                found = []
            # Avoid unrelated general health articles crowding out food evidence.
            web = [e for e in found if e.kind == 'web'][:2]
            extra.extend(e.model_copy(update={'passage': e.passage[:1000],
                'full_text': e.full_text and len(e.passage) <= 1000}) for e in web)
        extra = list({e.id: e for e in extra}.values())
        response = provider.structured('food_enrichment', {'foods': payload,
            'evidence': [e.model_dump() for e in extra], 'policy':
            '先从证据提取；没有对应证据可使用模型一般经验估算，必须basis明确说明经验估算及适用状态。价格不限定地区，为每kg/L可食部人民币粗估。不得编造来源URL，不得把同名生熟干湿状态混用；无法估算保留null。'}, Supplements)
        timestamp = time.time()
        known_urls = {e.url for e in extra if e.url}
        if any(set(row.source_urls) - known_urls for row in response.items):
            raise ValueError('食材估算引用了本次未检索到的来源')
    known = {i.id: i for i in missing}
    if len({row.ingredient_id for row in response.items}) != len(response.items) or any(row.ingredient_id not in known for row in response.items):
        raise ValueError('食材估算包含未请求或重复食材')
    known_urls = {e.url for e in extra if e.url}
    if any(set(row.source_urls) - known_urls for row in response.items):
        raise ValueError('食材估算引用了本次未检索到的来源')
    for row in response.items:
        old = known[row.ingredient_id]
        values = tuple(a if a is not None else b for a, b in zip(old.nutrition, (row.kcal, row.protein, row.carbs, row.fat)))
        if sum(v for v in values[1:] if v is not None) > 105:
            raise ValueError('食材估算宏量营养素超过每100单位可执行范围')
    repository.store.cache(key, {'response': response.model_dump(), 'evidence': [e.model_dump() for e in extra],
                                'estimated_at': timestamp})
    result = dict(selected)
    notes = []
    for row in response.items:
        old = known[row.ingredient_id]
        nutrient_values = (row.kcal, row.protein, row.carbs, row.fat)
        new_values = tuple(v if v is not None else supplement for v, supplement in zip(old.nutrition, nutrient_values))
        # Values with evidence remain estimates until a source-level review.
        mode = '检索辅助估算' if row.source_urls else '模型经验估算（非联网核验）'
        note = f'{old.name or old.id}：{mode}；{row.basis}；估算时间戳{timestamp}'
        source = old.source + '；' + note + ('；' + '；'.join(row.source_urls) if row.source_urls else '')
        updated = replace(old, nutrition=new_values, price=old.price if old.price is not None else row.price,
                          sodium_mg=old.sodium_mg if old.sodium_mg is not None else row.sodium_mg,
                          nutrition_ready=all(v is not None for v in new_values), status='estimated', source=source)
        repository.overrides[old.id] = updated
        result[old.id] = updated
        notes.append(note)
    unique = {e.id: e for e in [*evidence, *extra]}
    return result, list(unique.values()), notes
