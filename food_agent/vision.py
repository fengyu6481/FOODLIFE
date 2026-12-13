from __future__ import annotations

from pathlib import Path
from typing import List
from .data import RECIPES
from .models import DishCandidate


def recognize_dish(image_path: str | None, top_k: int = 3) -> List[DishCandidate]:
    """可替换视觉模型的稳定接口。

    本地演示优先从文件名匹配菜品；安装 transformers 后可在此注入
    Chinese-CLIP。不会上传图片，也不会把低置信结果伪装成确定识别。
    """
    names = [r.name for r in RECIPES]
    if not image_path:
        return []
    stem = Path(image_path).stem.lower()
    hits = [n for n in names if n.lower() in stem or any(k in stem for k in n[:3])]
    if hits:
        primary = hits[0]
        alternatives = [n for n in names if n != primary][: top_k - 1]
        return [DishCandidate(primary, 0.92, alternatives, "filename-demo")]
    return [DishCandidate("未确定菜品", 0.25, names[: max(0, top_k - 1)], "local-fallback")]
