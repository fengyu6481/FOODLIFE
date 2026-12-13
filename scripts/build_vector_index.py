"""Build a pinned BGE-small Chinese ONNX index, without server-side PyTorch."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import sys
import urllib.request

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from food_agent.knowledge import VectorIndex

REVISION = "75c43b069aac4d136ba6bc1122f995fedcfd2781"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", default=str(ROOT/"data"/"vector"))
    parser.add_argument("--source", type=Path, default=ROOT/"data/source/knowledge.json")
    args = parser.parse_args()
    output = Path(args.output)
    output.mkdir(parents=True, exist_ok=True)
    for remote, local in (("onnx/model_int8.onnx", "model.onnx"), ("tokenizer.json", "tokenizer.json")):
        destination = output/local
        if not destination.exists():
            url = f"https://huggingface.co/Xenova/bge-small-zh-v1.5/resolve/{REVISION}/{remote}"
            with urllib.request.urlopen(url, timeout=90) as response, destination.with_suffix(".partial").open("wb") as target:
                shutil.copyfileobj(response, target)
            destination.with_suffix(".partial").replace(destination)
    docs = sorted(json.loads(args.source.read_text(encoding="utf-8")), key=lambda d: d["id"])
    encoder = VectorIndex(output)
    import numpy as np
    vectors = []
    for i in range(0, len(docs), 4):
        vectors.extend(encoder.encode([d["title"]+" "+d["passage"] for d in docs[i:i+4]]))
    np.save(output/"embeddings.npy", np.asarray(vectors, dtype=np.float32), allow_pickle=False)
    manifest = {"model": "BAAI/bge-small-zh-v1.5", "onnx_export": "Xenova/bge-small-zh-v1.5", "revision": REVISION,
        "license": "MIT (model upstream)", "pooling": "CLS + L2 normalization", "documents": len(docs),
        "documents_sha256": hashlib.sha256(json.dumps(docs, ensure_ascii=False, sort_keys=True).encode()).hexdigest(),
        "files_sha256": {name: hashlib.sha256((output/name).read_bytes()).hexdigest() for name in ("model.onnx", "tokenizer.json", "embeddings.npy")}}
    (output/"manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(json.dumps(manifest, indent=2))


if __name__ == "__main__":
    main()
