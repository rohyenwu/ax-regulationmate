"""search(질문) → 그 시점에 시행 중이던 판의 조문 Top-K. (방법 1)

  1. 시점 추출   time_llm.extract_time  (LLM)
  2. 버전 필터링 규정마다 적용 기간이 그 시점과 겹치는 판만 남김
                 적용 기간 = 그 판 개정일 ~ 다음 판 개정일 전날 (현행 판은 끝 없음)
  3. 질문 임베딩 qwen3-embedding:0.6b, 지시문 붙여서
  4. 유사도 순위 남은 판의 조 중 cosine 순. 글이 같은 판들은 한 줄로 묶음
                 시점이 "비교"면 직전 판과 현행 판을 함께 보고, 글이 바뀐 조는 개정 전·후를 붙여서
                 앞쪽에 내놓음 (rank_compare)
  5. Top-K 반환  본문은 Neo4j에서 읽음

필요: Neo4j(.env), Ollama(qwen3-embedding:0.6b), 시점 추출 LLM(금오AI 또는 Ollama qwen3.5:9b, time_llm.py 참고),
      임베딩 파일 experiments/emb_cache/ (experiments/embed_all.py로 만듦)

사용
  from search.search import search
  search("2021년에 학교 유료주차장은 몇 시부터 몇 시까지 운영했어?")

  python search/search.py "질문" [오늘날짜]
"""
import datetime
import json
import os
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np
from dotenv import load_dotenv
from neo4j import GraphDatabase

sys.path.insert(0, str(Path(__file__).resolve().parent))
from time_llm import extract_time, post  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
EMB_DIR = Path(os.environ.get("SEARCH_EMB_DIR", ROOT / "experiments" / "emb_cache"))
EMB_MODEL = "qwen3-embedding:0.6b"
COMPARE_WINDOW = 10  # "비교" 질문에서 개정으로 바뀐 조를 앞으로 올릴 때 보는 순위 범위
INST = "Instruct: 질문에 답이 되는 대학 규정 조문을 찾아라\nQuery: "


class Index:
    """임베딩 파일과 판 정보를 한 번 읽어 둔다."""

    def __init__(self, emb_dir=EMB_DIR):
        self.docs = json.loads((emb_dir / "all_docs.json").read_text(encoding="utf-8"))  # 조 하나 = 판 하나의 조
        self.V = np.load(emb_dir / "all_qwen.npy")  # 서로 다른 글마다 벡터 하나 (길이 1)
        self.groups = defaultdict(list)  # 글 번호 → 그 글을 가진 조들 (여러 판)
        self.by_num = defaultdict(list)  # (규정, 조 번호) → 그 조 (여러 판)
        vers = defaultdict(set)
        for d in self.docs:
            self.groups[d["t"]].append(d)
            self.by_num[(d["reg_id"], d["num"])].append(d)
            vers[d["reg_id"]].add(d["date"])
        self.next_date, self.first, self.prev = {}, {}, {}
        cur = {d["reg_id"]: d["date"] for d in self.docs if d["cur"]}
        for rid, ds in vers.items():
            ds = sorted(ds)
            self.first[rid] = ds[0]
            for a, b in zip(ds, ds[1:] + [None]):
                self.next_date[(rid, a)] = b
            if rid in cur and len(ds) > 1:
                self.prev[rid] = ds[ds.index(cur[rid]) - 1]

    def in_scope(self, d, when):
        """조 d(판 하나)가 시점 when에 들어가는지"""
        w = when["when"]
        if w == "현행":
            return d["cur"]
        if w == "직전":
            return self.prev.get(d["reg_id"]) == d["date"]
        if w == "비교":
            return d["cur"] or self.prev.get(d["reg_id"]) == d["date"]
        if w == "제정":
            return self.first[d["reg_id"]] == d["date"]
        if w == "과거_모름":
            return not d["cur"]
        end = self.next_date[(d["reg_id"], d["date"])]  # 다음 판 개정일 (이 판 적용 기간의 다음 날)
        return d["date"] <= when["end"] and (end is None or end > when["start"])

    def rank(self, qvec, when, k):
        """유사도 순으로 글 덩어리를 보면서 시점 안의 판만 남긴다 → [(점수, [시점 안의 조…], [그 글을 가진 조 전부])]"""
        if when["when"] == "비교":
            return self.rank_compare(qvec, when, k)
        S = self.V @ qvec
        out = []
        for t in np.argsort(-S):
            g = [d for d in self.groups[t] if self.in_scope(d, when)]
            if g:
                out.append((float(S[t]), g, self.groups[t]))
                if len(out) >= k:
                    break
        return out

    def rank_compare(self, qvec, when, k):
        """"비교" 질문용 rank(). 같은 조의 개정 전 글과 후 글을 한 묶음으로 보고 묶음째 순서를 매긴다.
        유사도 1등 묶음은 그대로 두고, 그 뒤로 상위 COMPARE_WINDOW개 안에서 글이 바뀐 조를 먼저 놓는다
        (안 바뀐 조는 "무엇이 바뀌었나"의 답이 되기 어렵다). 그래서 점수 순서와 다를 수 있다."""
        S = self.V @ qvec
        bundles, seen, n = [], set(), 0
        for t in np.argsort(-S):
            g = [d for d in self.groups[t] if self.in_scope(d, when)]
            if not g or t in seen:
                continue
            d = max(g, key=lambda d: d["date"])
            ts = [t] + sorted({o["t"] for o in self.by_num[(d["reg_id"], d["num"])] if self.in_scope(o, when)}
                              - {t} - seen)
            seen.update(ts)
            bundles.append([(float(S[x]), [o for o in self.groups[x] if self.in_scope(o, when)], self.groups[x])
                            for x in ts])
            n += len(ts)
            if n >= max(k, COMPARE_WINDOW):
                break
        ordered = bundles[:1] + sorted(bundles[1:], key=lambda b: len(b) == 1)  # 안정 정렬: 바뀐 조 먼저
        return [r for b in ordered for r in b][:k]


_index = None
_driver = None


def embed_query(question):
    v = np.array(post("/api/embed", {"model": EMB_MODEL, "input": [INST + question]})["embeddings"][0], dtype=np.float32)
    return v / np.linalg.norm(v)


def article_text(driver, aid):
    """조 본문 + 아래 항·호·목 글 (원문 순서)"""
    rec = driver.execute_query(
        "MATCH (a:Article {id: $id}) "
        "OPTIONAL MATCH p = (a)-[:CONTAINS*]->(c) WHERE c.text IS NOT NULL "
        "WITH a, c, [r IN relationships(p) | r.order] AS ord ORDER BY ord "
        "RETURN a.text AS text, collect(c.text) AS kids", id=aid).records
    if not rec:
        return ""
    return "\n".join(x for x in [rec[0]["text"]] + rec[0]["kids"] if x)


def to_result(rank, score, group, text, whole, next_date):
    """반환 양식. group = 시점 안의 판, whole = 같은 글을 가진 판 전부 (시점 밖 포함)"""
    latest = max(group, key=lambda d: d["date"])
    same = [d for d in whole if d["reg_id"] == latest["reg_id"]]  # 글이 똑같은 다른 규정의 조는 뺀다
    last = max(same, key=lambda d: d["date"])
    return {"rank": rank, "score": round(score, 3), "reg_id": latest["reg_id"], "reg_name": latest["reg"],
            "num": latest["num"], "title": latest["title"], "text": text,
            "versions": sorted(d["date"] for d in group),  # 이 글이 들어 있는, 시점 안의 판 개정일
            "article_id": latest["id"],
            "from": min(d["date"] for d in same),  # 이 글이 처음 시행된 날
            "until": next_date[(last["reg_id"], last["date"])],  # 다른 글로 바뀐 판의 개정일. 뒤에 판이 없으면 None (현행이거나, 현행 판이 없는 규정)
            "is_current": any(d["cur"] for d in same)}  # 이 글이 현행 판에도 그대로 있는지


def reload_index():
    """임베딩 파일이 바뀌었을 때(규정 생성·개정·폐지) 다시 읽는다. 바꿔 끼우는 순간까지 옛 것으로 검색된다."""
    global _index
    _index = Index()


def warmup():
    """서버를 띄울 때 한 번 부르면 임베딩 파일·모델 2개·DB 연결을 미리 올려 둔다 (첫 질문도 빠르게)."""
    search("현행 학칙의 목적은?", k=1)


def search(question, today=None, k=5):
    """질문 → {"when": 시점, "results": [Top-k]}"""
    global _index, _driver
    if _index is None:
        _index = Index()
    if _driver is None:
        load_dotenv(ROOT / ".env")
        _driver = GraphDatabase.driver(os.environ["NEO4J_URI"],
                                       auth=(os.environ["NEO4J_USER"], os.environ["NEO4J_PASSWORD"]))
    today = today or datetime.date.today().isoformat()
    when = extract_time(question, today)
    ranked = _index.rank(embed_query(question), when, k)
    results = []
    for i, (score, group, whole) in enumerate(ranked, 1):
        latest = max(group, key=lambda d: d["date"])
        results.append(to_result(i, score, group, article_text(_driver, latest["id"]), whole, _index.next_date))
    return {"when": when, "results": results}


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit('사용: python search/search.py "질문" [오늘날짜 YYYY-MM-DD]')
    out = search(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else None)
    print(json.dumps(out, ensure_ascii=False, indent=2))
