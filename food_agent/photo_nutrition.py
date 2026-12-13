"""Photo estimates are private snapshots, never authoritative catalogue updates."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from .chat_provider import image_content
from .llm import LLMError


class PhotoError(LLMError):
    def __init__(self, message, status=502):
        super().__init__(message)
        self.status = status


class Checked(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Nutrients(Checked):
    kcal: float | None = Field(default=None, ge=0, le=1000)
    protein: float | None = Field(default=None, ge=0, le=100)
    carbs: float | None = Field(default=None, ge=0, le=100)
    fat: float | None = Field(default=None, ge=0, le=100)


class PhotoFood(Checked):
    name: str = Field(min_length=1, max_length=100)
    state: Literal['raw', 'cooked', 'ready', 'unknown']
    quantity: float = Field(gt=0, le=10000)
    unit: Literal['g', 'ml'] = 'g'
    portion: str = Field(default='', max_length=150)
    per_100: Nutrients
    assumptions: list[str] = Field(default_factory=list, max_length=10)


class PhotoPrediction(Checked):
    foods: list[PhotoFood] = Field(default_factory=list, max_length=30)
    assumptions: list[str] = Field(default_factory=list, max_length=12)
    message: str = Field(default='', max_length=500)


class PhotoRefinement(Checked):
    note: str = Field(default='', max_length=2000)
    foods: list[PhotoFood] | None = Field(default=None, min_length=1, max_length=30)
    consumed_fraction: float | None = Field(default=None, gt=0, le=1)

    @model_validator(mode='after')
    def content(self):
        if not self.note.strip() and self.foods is None and self.consumed_fraction is None:
            raise ValueError('请填写补充说明或调整份量')
        return self


class PhotoProvider:
    """A dedicated client: never falls back to a planner credential/client."""
    def __init__(self, client=None):
        self.client = client

    def predict(self, *, image=None, previous=None, note=''):
        # Validate/de-identify the image before making any external request.
        block = image_content(image) if image is not None else None
        if self.client is None:
            key = os.getenv('DEEPSEEK_VISION_API_KEY', '').strip()
            if not key:
                raise PhotoError('识图服务尚未配置专用密钥，请联系管理员。', 503)
            from openai import OpenAI
            self.client = OpenAI(api_key=key,
                base_url=os.getenv('DEEPSEEK_VISION_BASE_URL', 'https://api.deepseek.com'),
                timeout=90, max_retries=0)
        system = (Path(__file__).parent/'prompts/photo_nutrition.md').read_text(encoding='utf-8')
        content = [{'type': 'text', 'text': json.dumps({'previous': previous, 'correction': note}, ensure_ascii=False)}]
        if block:
            content.append(block)
        try:
            response = self.client.chat.completions.create(
                model=os.getenv('DEEPSEEK_VISION_MODEL', 'deepseek-flash'),
                messages=[{'role': 'system', 'content': system+'\nJSON Schema:\n'+json.dumps(PhotoPrediction.model_json_schema(), ensure_ascii=False)},
                          {'role': 'user', 'content': content}],
                response_format={'type': 'json_object'}, max_tokens=6000, temperature=.1,
                extra_body={'thinking': {'type': 'disabled'}})
            if response.choices[0].finish_reason == 'length':
                raise PhotoError('识图结果过长，请缩小拍摄范围后重试。')
            return PhotoPrediction.model_validate_json(response.choices[0].message.content or '')
        except PhotoError:
            raise
        except (ValidationError, ValueError, TypeError, IndexError, AttributeError) as exc:
            raise PhotoError('识图结果格式无效，请重新识别；此前结果已保留。') from exc
        except Exception as exc:
            status = getattr(exc, 'status_code', None)
            if status in (401, 403):
                raise PhotoError('识图服务鉴权失败，请联系管理员检查专用密钥。', 503) from exc
            if status == 429:
                raise PhotoError('识图服务暂时限流，请稍后重试。', 429) from exc
            if isinstance(exc, TimeoutError) or 'timeout' in type(exc).__name__.lower():
                raise PhotoError('识图服务响应超时，请重试；此前结果已保留。', 504) from exc
            raise PhotoError('识图服务暂不可用，请稍后重试；此前结果已保留。') from exc


def calculate(prediction: PhotoPrediction, catalog, fraction=1):
    if not prediction.foods:
        raise PhotoError(prediction.message or '未找到可估算的食物，请拍摄清晰的整餐照片。', 422)
    # Catalogue records have raw edible-weight baselines. Match only explicit
    # raw state and an unambiguous exact identity; never convert cooked grams.
    aliases = {}
    for item in catalog:
        for alias in {item.id, item.name, *item.aliases} - {''}:
            aliases.setdefault(alias, []).append(item)
    rows = []
    for food in prediction.foods:
        values = food.per_100.model_dump()
        matches = aliases.get(food.name, [])
        match = matches[0] if len(matches) == 1 else None
        source = '模型估算（非称重实测）'
        ingredient_id = None
        if food.state == 'raw' and match and match.status != 'pending' and match.amount_unit == food.unit:
            # Missing catalogue values stay missing; no selective silent filling.
            values = dict(zip(('kcal', 'protein', 'carbs', 'fat'), match.nutrition))
            source = '食品库基准 × 照片估计份量；'+match.source
            ingredient_id = match.id
        row = food.model_dump()
        row['per_100'] = values
        row.update(source=source, ingredient_id=ingredient_id,
            nutrition={k: None if v is None else round(v*food.quantity/100*fraction, 2) for k, v in values.items()})
        rows.append(row)
    totals = {k: None if any(r['nutrition'][k] is None for r in rows) else round(sum(r['nutrition'][k] for r in rows), 2)
              for k in ('kcal', 'protein', 'carbs', 'fat')}
    if all(v is None for v in totals.values()):
        raise PhotoError('无法估算这张照片的营养，请补充食物描述或重新拍照。', 422)
    return {'foods': rows, 'nutrition': totals, 'consumed_fraction': fraction,
            'assumptions': prediction.assumptions, 'message': prediction.message,
            'source': '照片估算', 'measured': False, 'schema_version': 1}


def prediction_from_snapshot(snapshot):
    return PhotoPrediction(foods=[PhotoFood.model_validate({k: row[k] for k in PhotoFood.model_fields}) for row in snapshot['foods']],
                           assumptions=snapshot['assumptions'], message=snapshot.get('message', ''))
