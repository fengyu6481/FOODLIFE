from __future__ import annotations

import re
from typing import Iterable, List
from .data import EVIDENCE
from .models import Evidence


def _tokens(text: str) -> set[str]:
    return {x for x in re.findall(r"[\u4e00-\u9fff]+|[a-zA-Z]+", text.lower()) if len(x) > 1}


def retrieve_evidence(query: str, top_k: int = 3) -> List[Evidence]:
    q = _tokens(query)
    ranked = []
    for source, passage in EVIDENCE:
        overlap = len(q & _tokens(source + passage))
        ranked.append((overlap / max(1, len(q)), source, passage))
    ranked.sort(reverse=True)
    return [Evidence(s, p, round(score, 3)) for score, s, p in ranked[:top_k]]
