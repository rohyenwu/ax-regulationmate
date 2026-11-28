"""라벨 다시 한 시험셋: 정답 조(여러 개 가능) + 정답 판(시점)이 하나로 정해지는 질문만.
Recall@1/@5 = 정답 조이면서 정답 판인 결과가 1등/5등 안에 있는 비율. LLM 판단 그대로 / LLM 판단이 맞았다고 칠 때 둘 다."""
import json, time
import numpy as np
src = open("route_test2.py", encoding="utf-8").read()
exec(src.split("# (질문, 기대 판단")[0])  # docs, V, groups, route, in_scope, search, prev, first, nxt

# (질문, 기대 시점 {when, start, end}, 정답 조 [(규정ID, 조)])
T = [
    ("2020년에 학칙상 졸업하려면 몇 학점을 따야 했어?", {"when": "날짜", "start": "2020-01-01", "end": "2020-12-31"}, [("210", "64")]),
    ("2019년에 외부강의를 하면 신고는 언제 해야 했어?", {"when": "날짜", "start": "2019-01-01", "end": "2019-12-31"}, [("52", "16")]),
    ("2021년에 한 학기에 최대 몇 학점까지 들을 수 있었어?", {"when": "날짜", "start": "2021-01-01", "end": "2021-12-31"}, [("210", "53")]),
    ("2022년에 일반휴학 중에 군입대하면 휴학이 어떻게 처리됐어?", {"when": "날짜", "start": "2022-01-01", "end": "2022-12-31"}, [("198", "27"), ("198", "28")]),
    ("나 2021학번인데 입학할 때 기준 졸업학점이 몇 학점이야?", {"when": "날짜", "start": "2021-03-01", "end": "2021-03-31"}, [("210", "64")]),
    ("작년 하반기에 창업휴학은 몇 학기까지 할 수 있었어?", {"when": "날짜", "start": "2025-07-01", "end": "2025-12-31"}, [("198", "28")]),
    ("3년 전 봄학기에는 한 학기에 최대 몇 학점까지 들을 수 있었어?", {"when": "날짜", "start": "2023-03-01", "end": "2023-06-30"}, [("210", "53")]),
    ("2년 전 이맘때는 외부강의 사례금 신고를 언제까지 해야 했어?", {"when": "날짜", "start": "2024-11-01", "end": "2024-11-30"}, [("52", "16")]),
    ("학칙 개정 전에는 자율전공학부 학생도 전과 30% 제한을 받았어?", {"when": "직전"}, [("210", "49")]),
    ("행동강령 개정 전에는 오래 친하게 지낸 사람이 준 금품도 신고해야 했어?", {"when": "직전"}, [("52", "15")]),
    ("요즘 졸업학점은 몇 학점이야?", {"when": "현행"}, [("210", "64")]),
    ("지금도 신입생은 첫 학기에 휴학 못 해?", {"when": "현행"}, [("210", "38")]),
    ("바뀐 휴학기간 규정 내용 알려줘", {"when": "현행"}, [("198", "28")]),
    ("학기당 이수학점이 개정됐다던데 지금은 몇 학점이야?", {"when": "현행"}, [("210", "53")]),
]

def route_ok(r, g):
    if r["when"] != g["when"]:
        return False
    if g["when"] != "날짜":
        return True
    s, e = r.get("start", ""), r.get("end", "")
    return s <= g["end"] and e >= g["start"]  # 기간이 겹치면 맞음

def rank(res, gold, g):
    for k, grp in enumerate(res):
        if any((x["reg_id"], x["num"]) in gold and in_scope(x, g) for x in grp):
            return k + 1
    return None

QV = embed([t[0] for t in T])
stat = {"route": 0, "llm1": 0, "llm5": 0, "or1": 0, "or5": 0}; ts = []; rows = []
for i, (q, g, gold) in enumerate(T):
    t = time.time(); r = route(q); ts.append(time.time() - t)
    ok = route_ok(r, g); stat["route"] += ok
    rl = rank(search(QV[i], r), set(gold), g)      # LLM 판단 그대로
    ro = rank(search(QV[i], g), set(gold), g)      # LLM 판단이 맞았다고 칠 때
    stat["llm1"] += rl == 1; stat["llm5"] += rl is not None and rl <= 5
    stat["or1"] += ro == 1; stat["or5"] += ro is not None and ro <= 5
    rows.append((i + 1, q, g, r, ok, rl, ro))
    print(f"{i+1}|{q}|기대 {g}|LLM {r}|{'O' if ok else 'X'}|LLM그대로 {rl or '-'}등|판단맞다고칠때 {ro or '-'}등|{ts[-1]:.0f}초", flush=True)
n = len(T)
print(f"\n== LLM 판단 {stat['route']}/{n}")
print(f"== LLM 그대로: Recall@1 {stat['llm1']}/{n}, Recall@5 {stat['llm5']}/{n}")
print(f"== 판단 맞다고 칠 때: Recall@1 {stat['or1']}/{n}, Recall@5 {stat['or5']}/{n}")
print(f"== LLM 평균 {sum(ts)/len(ts):.1f}초")
