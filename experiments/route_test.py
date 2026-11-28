"""방법 1 + LLM 라우팅: LLM이 시점(현행/날짜/기간)을 정하고, 그 시점에 시행 중이던 판의 조만 놓고 임베딩 검색."""
import json, sys, time, urllib.request
from collections import defaultdict
from pathlib import Path
import numpy as np

sys.argv = sys.argv[:1]
exec(open("old_test.py", encoding="utf-8").read().split("INST =")[0])  # docs, V, groups, TESTS 재사용
CUR_SRC = open("old_test.py", encoding="utf-8").read()
CUR = eval(CUR_SRC.split("CUR = ")[1].split("\nbody")[0])
LLM = "qwen3.5:9b"
TODAY = "2026-11-19"
INST = "Instruct: 질문에 답이 되는 대학 규정 조문을 찾아라\nQuery: "

def post(path, body):
    req = urllib.request.Request("http://127.0.0.1:11434" + path, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=600) as r:
        return json.loads(r.read())

SCHEMA = {"type": "object", "properties": {
    "when": {"type": "string", "enum": ["현행", "과거"]},
    "start": {"type": "string", "description": "YYYY-MM-DD, 과거일 때만"},
    "end": {"type": "string", "description": "YYYY-MM-DD, 과거일 때만"}}, "required": ["when"]}
SYS = (f"오늘은 {TODAY}이다. 대학 규정 질문이 지금 규정(현행)을 묻는지, 과거 특정 시점의 규정을 묻는지 판단하라.\n"
       "과거면 그 시점을 기간으로: '2020년' → 2020-01-01~2020-12-31, '2017년 초' → 2017-01-01~2017-03-31, "
       "'2023년 상반기' → 2023-01-01~2023-06-30, '2020년 1월 1일' → 2020-01-01~2020-01-01, '작년' → 작년 1년.\n"
       "날짜나 과거 표현이 없으면 현행. JSON만 출력.")

def route(q):
    out = post("/api/chat", {"model": LLM, "stream": False, "think": False, "format": SCHEMA,
                             "options": {"temperature": 0},
                             "messages": [{"role": "system", "content": SYS}, {"role": "user", "content": q}]})
    return json.loads(out["message"]["content"])

# 판별 시행 기간: (reg_id, date) → 다음 판 시행일
vers = defaultdict(set)
for d in docs:
    vers[d["reg_id"]].add(d["date"])
nxt = {}
for rid, ds in vers.items():
    ds = sorted(ds)
    for a, b in zip(ds, ds[1:] + [None]):
        nxt[(rid, a)] = b

def in_scope(d, r):
    if r["when"] == "현행":
        return d["cur"]
    s, e = r.get("start") or "0000", r.get("end") or "9999"
    end = nxt[(d["reg_id"], d["date"])]
    return d["date"] <= e and (end is None or end > s)

def embed(qs):
    Q = np.array(post("/api/embed", {"model": "qwen3-embedding:0.6b", "input": [INST + q for q in qs]})["embeddings"], dtype=np.float32)
    return Q / np.linalg.norm(Q, axis=1, keepdims=True)

def search(qvec, r, k=50):
    """범위 안 조만: 글 덩어리 점수로 줄 세우고, 덩어리 안에서도 범위 안 판만 남김"""
    S = V @ qvec
    out = []
    for t in np.argsort(-S):
        g = [x for x in groups[t] if in_scope(x, r)]
        if g:
            out.append(g)
            if len(out) >= k:
                break
    return out

def lab(g):
    ds = sorted(x["date"] for x in g)
    return f"{g[0]['reg'].replace('국립금오공과대학교 ','')} 제{g[0]['num']}조({g[0]['title']}) [{ds[0]}{'~'+ds[-1] if len(ds)>1 else ''}]"

old_q = [t[0] for t in TESTS]
cur_q = [t[0] for t in CUR]
QV = embed(old_q + cur_q)
llm_t = []

print("===== 옛 버전 질문 =====")
a1 = v1 = v5 = 0
for i, (q, rid, num, s, e) in enumerate(TESTS):
    t = time.time(); r = route(q); llm_t.append(time.time() - t)
    res = search(QV[i], r)
    art = lambda g: any(x["reg_id"] == rid and x["num"] == num for x in g)
    ver = lambda g: any(x["reg_id"] == rid and x["num"] == num and s <= x["date"] < e for x in g)
    ra = next((k + 1 for k, g in enumerate(res) if art(g)), None)
    rv = next((k + 1 for k, g in enumerate(res) if ver(g)), None)
    a1 += ra is not None and ra <= 5; v1 += rv == 1; v5 += rv is not None and rv <= 5
    print(f"Q{i+1}. {q}\n   LLM: {r}  ({llm_t[-1]:.1f}초)\n   맞는 조 {ra or '-'}등 / 맞는 버전 {rv or '-'}등 | 1등: {lab(res[0])}")
print(f"== 옛 질문: 맞는 버전 1등 {v1}/10, 맞는 버전 5등 안 {v5}/10, 맞는 조 5등 안 {a1}/10")

print("\n===== 현행 질문 =====")
c1 = c5 = 0; route_ok = 0
for j, (q, reg, keys) in enumerate(CUR):
    t = time.time(); r = route(q); llm_t.append(time.time() - t)
    route_ok += r["when"] == "현행"
    res = search(QV[len(TESTS) + j], r)
    m = lambda x: (reg is None or reg in x["reg"]) and any(k in x["title"] for k in keys)
    rv = next((k + 1 for k, g in enumerate(res) if any(m(x) and x["cur"] for x in g)), None)
    c1 += rv == 1; c5 += rv is not None and rv <= 5
    print(f"Q{j+1}. {q} | LLM: {r['when']} | 현행판 {rv or '-'}등 | 1등: {lab(res[0])}")
print(f"== 현행 질문: LLM이 '현행'으로 판단 {route_ok}/18, 현행판 1등 {c1}/18, 5등 안 {c5}/18")
print(f"LLM 평균 {sum(llm_t)/len(llm_t):.1f}초")
