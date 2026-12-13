"""Fetch an explicit source allowlist; archive short verbatim chunks and hashes.

Run with DEEPSEEK_API_KEY, optionally --stdout to transfer public records only.
No model-generated prose is promoted to source evidence.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import urllib.request

SOURCES = [
    ("https://www.nhc.gov.cn/sps/c100088/202505/6b7a718abd4848e8a3e98fc561a8858b.shtml", "2025-05-16", "一般膳食科普；不能替代个体医嘱"),
    ("https://www.nhc.gov.cn/xcs/nwwd/202002/2d772d9f7b6449799dbad59352b00af9.shtml", "2020-02", "疫情期间儿童饮食科普历史资料；不是个人营养处方"),
    ("https://www.nhc.gov.cn/xcs/nwwd/202002/0c94bc84fd0949679282be6a40e208f6.shtml", "2020-02", "疫情期间糖尿病营养科普历史资料；需核对较新指南及个人医嘱"),
]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--stdout", action="store_true")
    args = parser.parse_args()
    records = []
    for url, published, scope in SOURCES:
        req = urllib.request.Request("https://api.deepseek.com/v1/tools/fetch", data=json.dumps({"url": url}).encode(),
            headers={"Authorization": "Bearer "+os.environ["DEEPSEEK_API_KEY"], "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=25) as response:
            page = json.load(response)
        text = page.get("content", "")
        if len(text) < 150:
            print("跳过未取得实质正文的来源："+url, file=sys.stderr)
            continue
        # Exclude site footer. Chunk along paragraph boundaries with a cap;
        # preserving text prevents a model summary becoming false quotation.
        text = text.split("地址：北京市")[0]
        paragraphs = re.split(r"\n\s*\n", text)
        chunks, buffer = [], ""
        for paragraph in paragraphs:
            if len(buffer)+len(paragraph) > 700 and buffer:
                chunks.append(buffer.strip())
                buffer = ""
            buffer += paragraph+"\n\n"
        if buffer.strip():
            chunks.append(buffer.strip())
        version = hashlib.sha256(text.encode()).hexdigest()
        for index, chunk in enumerate(chunks):
            records.append({"id": "nhc-"+hashlib.sha256(url.encode()).hexdigest()[:10]+f"-{index}",
                "title": page.get("title", "国家卫健委公开资料")+"（"+scope+"）", "url": url, "passage": chunk,
                "retrieved_at": datetime.now(timezone.utc).isoformat(), "published_at": published,
                "kind": "local", "full_text": True, "score": 0, "source_version": version,
                "license_note": "国家卫健委网页；仅作来源引用，未声明开放许可，不作完整文献再分发"})
    output = json.dumps(records, ensure_ascii=True, indent=2)
    if args.stdout:
        print(output)
    else:
        (Path(__file__).resolve().parent.parent/"data"/"knowledge.json").write_text(output, encoding="utf-8")
    return records


if __name__ == "__main__":
    main()
