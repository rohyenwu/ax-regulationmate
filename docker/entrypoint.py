"""search 컨테이너 시작 순서

 1. 데이터(그래프 파일, 임베딩)가 /data에 없으면 GitHub Release에서 받는다
 2. Neo4j가 뜰 때까지 기다리고, 비어 있으면 그래프를 채운다 (처음 한 번, 1~3분)
 3. Ollama가 뜰 때까지 기다리고, 모델이 없으면 받는다 (처음 한 번, 약 7GB)
 4. 모델·임베딩을 미리 올려 두고(warmup) API 서버를 연다 (포트 8000)
"""
import json
import os
import sys
import time
import urllib.request
import zipfile
from pathlib import Path

sys.path.insert(0, "/app")
sys.path.insert(0, "/app/graph")

DATA = Path(os.environ.get("DATA_DIR", "/data"))
BASE = os.environ.get("DATA_BASE_URL", "https://github.com/rohyenwu/ax-regulationmate/releases/download/data-v1")
OLLAMA = os.environ.get("OLLAMA_URL", "http://ollama:11434")
# 시점 추출을 금오AI로 하면(KUMOH_AI_API_KEY·KUMOH_AI_MODEL) 로컬 LLM은 안 받는다 → 임베딩 모델만
USE_KUMOH = bool(os.environ.get("KUMOH_AI_API_KEY") and os.environ.get("KUMOH_AI_MODEL"))
MODELS = ["qwen3-embedding:0.6b"] + ([] if USE_KUMOH else [os.environ.get("SEARCH_LLM", "qwen3.5:9b")])


def log(*a):
    print("[시작]", *a, flush=True)


def download(name):
    dst = DATA / name
    if dst.exists():
        return dst
    log(f"{name} 받는 중 … ({BASE}/{name})")
    tmp = dst.with_suffix(dst.suffix + ".part")
    urllib.request.urlretrieve(f"{BASE}/{name}", tmp)
    tmp.rename(dst)
    return dst


def step_data():
    DATA.mkdir(parents=True, exist_ok=True)
    download("graph.jsonl.gz")
    emb = DATA / "emb_cache"
    if not (emb / "all_qwen.npy").exists():
        z = download("emb_cache.zip")
        log("임베딩 압축 푸는 중")
        with zipfile.ZipFile(z) as f:
            f.extractall(emb)
    os.environ["SEARCH_EMB_DIR"] = str(emb)


def step_neo4j():
    from neo4j import GraphDatabase
    from import_graph import import_graph, node_count
    drv = GraphDatabase.driver(os.environ["NEO4J_URI"], auth=(os.environ["NEO4J_USER"], os.environ["NEO4J_PASSWORD"]))
    for _ in range(120):
        try:
            drv.verify_connectivity()
            break
        except Exception:
            log("Neo4j 기다리는 중")
            time.sleep(5)
    else:
        sys.exit("Neo4j에 연결하지 못했습니다")
    if node_count(drv) == 0:
        log("그래프 채우는 중 (처음 한 번)")
        import_graph(drv, DATA / "graph.jsonl.gz", log=log)
    log(f"그래프 노드 {node_count(drv)}개")
    drv.close()


def ollama(path, body=None, timeout=10):
    req = urllib.request.Request(OLLAMA + path, data=json.dumps(body).encode() if body else None,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def step_ollama():
    for _ in range(120):
        try:
            have = {m["name"] for m in json.loads(ollama("/api/tags"))["models"]}
            break
        except Exception:
            log("Ollama 기다리는 중")
            time.sleep(5)
    else:
        sys.exit("Ollama에 연결하지 못했습니다")
    for m in MODELS:
        if m not in have:
            log(f"모델 {m} 받는 중 (처음 한 번, 몇 분 걸림)")
            ollama("/api/pull", {"model": m, "stream": False}, timeout=7200)
    log("모델 준비됨:", ", ".join(MODELS))


if __name__ == "__main__":
    step_data()
    step_neo4j()
    step_ollama()
    from search.search import warmup
    from search.time_llm import llm_name
    log("시점 추출 LLM:", llm_name())
    log("warmup (모델을 메모리에 올림)")
    warmup()
    log("준비 끝 → http://localhost:8000/docs")
    os.execvp("uvicorn", ["uvicorn", "search.api:app", "--host", "0.0.0.0", "--port", "8000"])
