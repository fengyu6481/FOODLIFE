"""Validate both relationships and readiness; unknown values are not zero."""
import argparse
import hashlib
import json
from pathlib import Path
import sys
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from food_agent.food_database import validate_bundle

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, default=ROOT / "data/source/bundle.json")
    parser.add_argument("--skip-vector", action="store_true")
    args = parser.parse_args()
    bundle = json.loads(args.source.read_text(encoding="utf-8"))
    validate_bundle(bundle)
    index = None
    if not args.skip_vector:
        folder = ROOT / "data/vector"
        index = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
        docs = sorted(bundle["knowledge"], key=lambda d: d["id"])
        digest = hashlib.sha256(json.dumps(docs, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
        if index.get("documents_sha256") != digest or index.get("documents") != len(docs):
            raise ValueError("向量索引和规范知识片段版本不一致")
        for name, expected in index["files_sha256"].items():
            if hashlib.sha256((folder / name).read_bytes()).hexdigest() != expected:
                raise ValueError("向量索引文件校验失败: " + name)
    print(json.dumps({"valid_structure": True, "vector_index_valid": index is not None,
        "vector_documents": index["documents"] if index else None, "counts": bundle["manifest"]["counts"],
        "note": "结构和索引校验通过不等于全部记录已完成语义/来源验收，见ready及缺口统计"}, ensure_ascii=False))
