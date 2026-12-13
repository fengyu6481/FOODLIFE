"""Structured ingredient repository, BM25/vector retrieval and bounded web evidence."""
from __future__ import annotations

from collections import Counter
from dataclasses import replace
import hashlib
from functools import lru_cache
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import time
from urllib.parse import urlsplit

import numpy as np

from .domain import EvidenceRecord
from .ingredients import Ingredient, LocalIngredientRepository
from .storage import Store


ROOT = Path(__file__).resolve().parent.parent


class IngredientRepository:
    def __init__(self, store: Store):
        self.store = store
        self.overrides = {}
        self.recipe_hints = []
        from .food_database import demo_mode
        if demo_mode() and not store.records("ingredients"):
            store.upsert("ingredients", [{"id": i.id, "group": i.group, "price": i.price, "unit": i.unit,
                "nutrition": list(i.nutrition), "allergens": list(i.allergens), "source": i.source,
                "status": "demo", "version": "demo-v1"} for i in LocalIngredientRepository().all()])

    def all(self):
        from .food_database import demo_mode
        if not demo_mode():
            base = LocalIngredientRepository().all()
        else:
            base = [Ingredient(r["id"], r["group"], float(r["price"]), r["unit"], tuple(r["nutrition"]), tuple(r["allergens"]), r["source"]) for r in self.store.records("ingredients")]
        records = {i.id: i for i in base}
        records.update(self.overrides)
        return list(records.values())

    def resolve(self, value):
        try:
            return LocalIngredientRepository().resolve(value)
        except ValueError:
            matches = [i.id for i in self.overrides.values() if value in {i.id, i.name, *i.aliases}]
            if len(matches) != 1:
                raise ValueError('食材标识不存在或存在歧义：'+value)
            return matches[0]

    def use_snapshot(self, revision):
        """Restore only this revision's estimates, preserving current known facts."""
        self.overrides.clear()
        self.recipe_hints = []
        if revision is None:
            return
        local = {i.id: i for i in self.all()}
        for row in revision.context_snapshot.get('food_estimates', []):
            old = local.get(row.get('id'))
            if old is None and str(row.get('id', '')).startswith('extra-') and row.get('status') == 'estimated':
                version = next(iter(local.values())).data_version if local else None
                if row.get('data_version') == version:
                    restored = dict(row)
                    for key in ('nutrition', 'allergens', 'aliases'):
                        restored[key] = tuple(restored[key])
                    self.overrides[row['id']] = Ingredient(**restored)
                continue
            if not old or row.get('data_version') != old.data_version or row.get('status') != 'estimated':
                continue
            values = row.get('nutrition', [])
            if len(values) != 4:
                continue
            nutrients = tuple(a if a is not None else b for a, b in zip(old.nutrition, values))
            self.overrides[old.id] = replace(old, nutrition=nutrients,
                price=old.price if old.price is not None else row.get('price'),
                sodium_mg=old.sodium_mg if old.sodium_mg is not None else row.get('sodium_mg'),
                nutrition_ready=all(v is not None for v in nutrients), status='estimated', source=row.get('source', old.source))


def tokens(text):
    # Chinese bigrams avoid treating a whole Chinese sentence as a single token.
    text = text.lower()
    result = re.findall(r"[a-z0-9]+", text)
    for span in re.findall(r"[\u4e00-\u9fff]+", text):
        result.extend(span[i:i+2] for i in range(max(1, len(span)-1)))
    return result


class VectorIndex:
    def __init__(self, folder: Path):
        self.folder = folder
        self._session = None
        self._tokenizer = None

    def encode(self, texts):
        if self._session is None:
            import onnxruntime as ort
            from tokenizers import Tokenizer
            options = ort.SessionOptions()
            options.intra_op_num_threads = 1
            options.inter_op_num_threads = 1
            self._session = ort.InferenceSession(str(self.folder / "model.onnx"), sess_options=options, providers=["CPUExecutionProvider"])
            self._tokenizer = Tokenizer.from_file(str(self.folder / "tokenizer.json"))
            self._tokenizer.enable_truncation(max_length=512)
            self._tokenizer.enable_padding()
        batch = self._tokenizer.encode_batch(texts)
        feed = {"input_ids": np.array([e.ids for e in batch], dtype=np.int64),
                "attention_mask": np.array([e.attention_mask for e in batch], dtype=np.int64),
                "token_type_ids": np.array([e.type_ids for e in batch], dtype=np.int64)}
        required = {x.name for x in self._session.get_inputs()}
        output = self._session.run(None, {k: v for k, v in feed.items() if k in required})[0]
        embedding = output[:, 0] if output.ndim == 3 else output
        return embedding / np.maximum(np.linalg.norm(embedding, axis=1, keepdims=True), 1e-12)


@lru_cache(maxsize=2)
def shared_vector(folder: str):
    return VectorIndex(Path(folder))


def safe_url(url):
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        if parts.scheme not in ("http", "https") or not host or parts.username or parts.password:
            return False
        if host.lower() in ("localhost",) or host.lower().endswith((".local", ".internal")):
            return False
        try:
            if not ipaddress.ip_address(host).is_global:
                return False
        except ValueError:
            pass
        return True
    except ValueError:
        return False


def authoritative(url):
    host = (urlsplit(url).hostname or "").lower()
    return host.endswith(".gov.cn") or host == "gov.cn" or host == "cnsoc.org" or host.endswith(".cnsoc.org") or host.endswith(".edu.cn") or host in ("www.who.int", "www.cdc.gov", "diabetesjournals.org")


class SearchProvider:
    def __init__(self, api_key=None, client=None):
        import httpx
        self.key = api_key if api_key is not None else os.getenv("DEEPSEEK_API_KEY", "")
        self.client = client or httpx.Client(timeout=12, follow_redirects=False)

    def _post(self, route, payload, timeout=12):
        if not self.key:
            raise RuntimeError("未配置联网检索密钥")
        deadline = time.monotonic()+timeout
        response = self.client.post("https://api.deepseek.com/v1/tools/"+route,
                                    headers={"Authorization": "Bearer "+self.key}, json=payload, timeout=timeout)
        remaining = deadline-time.monotonic()
        if (response.status_code == 429 or response.status_code >= 500) and remaining > .25:
            # A single immediate bounded retry; no long blocking backoff.
            response = self.client.post("https://api.deepseek.com/v1/tools/"+route,
                                        headers={"Authorization": "Bearer "+self.key}, json=payload, timeout=remaining)
        response.raise_for_status()
        return response.json()

    def search(self, query, timeout=12):
        return self._post("search", {"query": query[:128], "count": 5, "need_content": True}, timeout).get("results", [])

    def fetch(self, url, timeout=12):
        if not safe_url(url):
            raise ValueError("不支持的证据网址")
        return self._post("fetch", {"url": url}, timeout)


class EvidenceProvider:
    def __init__(self, store: Store, search=None, vector_dir=None):
        self.store, self.search = store, search
        self.notices = []
        self.vector_dir = Path(vector_dir or os.getenv("FOOD_AGENT_VECTOR_DIR", str(ROOT / "data" / "vector")))
        self._vector = None
        from .food_database import FoodCatalog, demo_mode
        bundle = ROOT / "data" / "knowledge.json"
        if not demo_mode():
            self.catalog = FoodCatalog()
        elif bundle.exists():
            self.store.upsert("documents", json.loads(bundle.read_text(encoding="utf-8")))

    def local(self, query, top_k=4):
        self.notices = []
        docs = sorted(self.catalog.records("knowledge"), key=lambda r: r["id"]) if hasattr(self, "catalog") else self.store.records("documents")
        if not docs:
            self.notices.append("本地文档库为空。")
            return []
        corpus = [tokens(d["title"]+" "+d["passage"]) for d in docs]
        q = set(tokens(query))
        avg = sum(map(len, corpus))/len(corpus) or 1
        frequency = Counter(t for ts in corpus for t in set(ts))
        scores = []
        for ts in corpus:
            tf = Counter(ts)
            scores.append(sum(math.log(1+(len(corpus)-frequency[t]+.5)/(frequency[t]+.5))*tf[t]*2.5/(tf[t]+1.5*(.25+.75*len(ts)/avg)) for t in q if tf[t]))
        ranked = sorted(range(len(docs)), key=lambda i: scores[i], reverse=True)
        fusion = {i: 1/(60+rank) for rank, i in enumerate(ranked, 1) if scores[i] > 0}
        try:
            manifest_path = self.vector_dir / "manifest.json"
            if not manifest_path.exists():
                raise FileNotFoundError("未构建向量索引")
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            digest = hashlib.sha256(json.dumps(docs, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
            if digest != manifest["documents_sha256"]:
                raise ValueError("向量索引与当前文档版本不一致")
            for name, expected in manifest.get("files_sha256", {}).items():
                if hashlib.sha256((self.vector_dir / name).read_bytes()).hexdigest() != expected:
                    raise ValueError("向量索引文件校验失败")
            if self._vector is None:
                self._vector = shared_vector(str(self.vector_dir.resolve()))
            vector = self._vector.encode(["为这个句子生成表示以用于检索相关文章："+query])[0]
            vectors = np.load(self.vector_dir / "embeddings.npy", allow_pickle=False)
            if len(vectors) != len(docs):
                raise ValueError("向量索引条数与文档不一致")
            order = np.argsort(-(vectors @ vector))
            for rank, i in enumerate(order, 1):
                fusion[int(i)] = fusion.get(int(i), 0)+1/(60+rank)
        except (ImportError, OSError, ValueError, KeyError, RuntimeError) as exc:
            self.notices.append("当前使用 BM25；向量检索不可用或索引待更新（"+type(exc).__name__+"）。")
        return [EvidenceRecord.model_validate({**docs[i], "score": round(fusion[i], 6)}) for i in sorted(fusion, key=fusion.get, reverse=True)[:top_k]]

    def retrieve(self, query, explicit_web=False, health=False):
        evidence = self.local(query)
        required_topics = [t for t in ("糖尿病", "儿童") if t in query or t == "儿童" and "小孩" in query]
        missing_topic = any(not any(t in e.passage for e in evidence) for t in required_topics)
        if not self.search or not (explicit_web or len(evidence) < 2 or missing_topic):
            return evidence
        # Only a generic topic query reaches the search provider. Do not send
        # conversation history, member names or medical records to search.
        key = hashlib.sha256((query+str(health)).encode()).hexdigest()
        cached = self.store.cached(key)
        if cached is not None:
            return evidence + [EvidenceRecord.model_validate(x) for x in cached]
        web, fetched, seen = [], 0, set()
        deadline = time.monotonic()+35
        queries = [query[:128]]
        if health:
            queries = [(query+" site:nhc.gov.cn")[:128], (query+" site:cnsoc.org")[:128]]
        try:
            for search_query in queries[:2]:
                remaining = deadline-time.monotonic()
                if remaining <= 1:
                    break
                results = self.search.search(search_query, timeout=min(10, remaining))
                for row in results:
                    url = row.get("url", "")
                    if not safe_url(url) or url in seen or health and not authoritative(url):
                        continue
                    seen.add(url)
                    if fetched >= 3 or deadline-time.monotonic() <= 1:
                        break
                    fetched += 1
                    try:
                        passage = row.get("content") or ""
                        if len(passage) < 150:
                            page = self.search.fetch(url, timeout=min(8, deadline-time.monotonic()))
                            passage = page.get("content", "")
                        full = len(passage) >= 150
                        if not full:
                            passage = row.get("summary") or row.get("snippet", "")
                    except Exception:
                        passage, full = row.get("summary") or row.get("snippet", ""), False
                    if passage:
                        web.append(EvidenceRecord(id="web-"+hashlib.sha256(url.encode()).hexdigest()[:16],
                            title=row.get("title") or url, url=url, passage=passage[:7000],
                            published_at=row.get("date"), kind="web", full_text=full))
                if fetched >= 3:
                    break
        except Exception:
            self.notices.append("联网检索失败或超时，使用已有证据；没有取得的资料不视为已核验。")
        if not web:
            self.notices.append("未获得可用的联网证据。")
        self.store.cache(key, [e.model_dump() for e in web])
        return evidence+web
