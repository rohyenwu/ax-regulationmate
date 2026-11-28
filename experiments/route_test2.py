"""연도 없는 옛 질문 + 헷갈리는 현행 질문으로 LLM 시점 판단 시험."""
import json, time
from collections import defaultdict
import numpy as np
src = open("route_test.py", encoding="utf-8").read()
exec(src.split("old_q = ")[0])  # docs, V, groups, post, embed, nxt, vers, TODAY, INST

SCHEMA = {"type": "object", "properties": {
    "when": {"type": "string", "enum": ["현행", "날짜", "직전", "제정", "과거_모름"]},
    "start": {"type": "string"}, "end": {"type": "string"}}, "required": ["when"]}
SYS = (f"오늘은 {TODAY}이다. 대학 규정 질문이 어느 시점의 규정을 묻는지 판단하라.\n"
       "- 현행: 지금 규정을 물음 (시점 표현이 없거나 '지금', '요즘', '현재', '바뀐 뒤' 등)\n"
       "- 날짜: 과거 시점을 날짜로 바꿀 수 있음. start~end에 YYYY-MM-DD로. 예 '2020년' → 2020-01-01~2020-12-31, "
       "'작년' → 작년 1년, '3년 전' → 그해 1년, '지난 학기' → 지난 학기 기간, '2021학번 입학할 때' → 2021-03-01~2021-03-31, "
       "'코로나 때' → 2020-01-01~2022-12-31\n"
       "- 직전: '개정 전', '바뀌기 전', '이전 규정'처럼 바로 앞 판\n"
       "- 제정: '처음 만들어졌을 때', '제정 당시'\n"
       "- 과거_모름: '예전에는', '옛날에는'처럼 과거지만 언제인지 모름\n"
       "JSON만 출력.")

def route(q):
    out = post("/api/chat", {"model": LLM, "stream": False, "think": False, "format": SCHEMA,
                             "options": {"temperature": 0},
                             "messages": [{"role": "system", "content": SYS}, {"role": "user", "content": q}]})
    return json.loads(out["message"]["content"])

first = {rid: min(ds) for rid, ds in vers.items()}
curdate = {d["reg_id"]: d["date"] for d in docs if d["cur"]}
prev = {}
for rid, ds in vers.items():
    ds = sorted(ds)
    if rid in curdate and len(ds) > 1:
        prev[rid] = ds[ds.index(curdate[rid]) - 1]

def in_scope(d, r):
    w = r["when"]
    if w == "현행": return d["cur"]
    if w == "직전": return prev.get(d["reg_id"]) == d["date"]
    if w == "제정": return first[d["reg_id"]] == d["date"]
    if w == "과거_모름": return not d["cur"]
    s, e = r.get("start") or "0000", r.get("end") or "9999"
    end = nxt[(d["reg_id"], d["date"])]
    return d["date"] <= e and (end is None or end > s)

def search(qvec, r, k=50):
    S = V @ qvec
    out = []
    for t in np.argsort(-S):
        g = [x for x in groups[t] if in_scope(x, r)]
        if g:
            out.append(g)
            if len(out) >= k: break
    return out

# (질문, 기대 판단, 날짜면 기대 기간 안에 들어가야 할 날짜, 규정ID, 조)
TESTS2 = [
    ("개정 전 학칙에서는 졸업학점이 몇 학점이었어?", "직전", None, "210", "64"),
    ("예전에는 신입생도 입학하자마자 휴학할 수 있었어?", "과거_모름", None, "210", "38"),
    ("작년에 학사운영규정상 휴학기간은 어떻게 돼 있었어?", "날짜", "2025-06-01", "198", "28"),
    ("나 2021학번인데 입학할 때 기준 졸업학점이 몇 학점이야?", "날짜", "2021-03-01", "210", "64"),
    ("행동강령 처음 만들어졌을 때 외부강의 신고는 어떻게 했어?", "제정", None, "52", "16"),
    ("3년 전에는 한 학기에 최대 몇 학점까지 들을 수 있었어?", "날짜", "2023-06-01", "210", "53"),
    ("코로나 때 휴학 중에 군입대하면 어떻게 처리됐어?", "날짜", "2021-06-01", "198", "28"),
    ("지난 학기에는 외부강의 사례금 신고 기한이 어땠어?", "날짜", "2026-05-01", "52", "16"),
    ("요즘 졸업학점은 몇 학점이야?", "현행", None, "210", "64"),
    ("지금도 신입생은 첫 학기에 휴학 못 해?", "현행", None, "210", "38"),
    ("바뀐 휴학기간 규정 내용 알려줘", "현행", None, "198", "28"),
    ("학기당 이수학점이 개정됐다던데 지금은 몇 학점이야?", "현행", None, "210", "53"),
]
QV = embed([t[0] for t in TESTS2])
ok_route = top1 = top5 = 0; ts = []
for i, (q, exp, day, rid, num) in enumerate(TESTS2):
    t = time.time(); r = route(q); ts.append(time.time() - t)
    good = r["when"] == exp and (exp != "날짜" or (r.get("start", "") <= day <= r.get("end", "")))
    ok_route += good
    res = search(QV[i], r)
    rk = next((k + 1 for k, g in enumerate(res) if any(x["reg_id"] == rid and x["num"] == num for x in g)), None)
    top1 += rk == 1; top5 += rk is not None and rk <= 5
    g = res[0]; ds = sorted(x["date"] for x in g)
    print(f"Q{i+1}. {q}\n   기대: {exp}{' '+day if day else ''} | LLM: {r} {'⭕' if good else '❌'} ({ts[-1]:.0f}초)\n"
          f"   그 범위에서 정답 조 {rk or '-'}등 | 1등: {g[0]['reg'].replace('국립금오공과대학교 ','')} 제{g[0]['num']}조({g[0]['title']}) [{ds[0]}{'~'+ds[-1] if len(ds)>1 else ''}]")
print(f"\n== LLM 판단 맞음 {ok_route}/{len(TESTS2)}, 정답 조 1등 {top1}/{len(TESTS2)}, 5등 안 {top5}/{len(TESTS2)}, LLM 평균 {sum(ts)/len(ts):.1f}초")
