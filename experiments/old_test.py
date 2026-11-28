"""옛 버전 묻는 질문 시험 (모든 버전 임베딩, qwen3-embedding). 같은 글은 한 덩어리로 순위 매김."""
import json, sys, urllib.request
from collections import defaultdict
from pathlib import Path
import numpy as np

OUT = Path(__file__).parent / "emb_cache"
docs = json.loads((OUT / "all_docs.json").read_text(encoding="utf-8"))
V = np.load(OUT / "all_qwen.npy")
groups = defaultdict(list)  # 글 번호 -> 그 글을 가진 조들
for d in docs:
    groups[d["t"]].append(d)

# (질문, 규정ID, 조번호, 정답 버전 시작일 이상, 끝일 미만)
TESTS = [
    ("2020년에 학칙상 졸업하려면 몇 학점을 따야 했어?", "210", "64", "2017-05-25", "2023-12-29"),
    ("2017년 초에 컴퓨터소프트웨어공학과 졸업학점은 몇 학점이었어?", "210", "64", "2016-01-01", "2017-05-25"),
    ("2022년에는 신입생이 입학한 학기에 바로 휴학할 수 있었어?", "210", "38", "2000-01-01", "2023-09-27"),
    ("2019년에 외부강의를 하려면 미리 신고해야 했어?", "52", "16", "2018-08-14", "2020-07-20"),
    ("2016년에 외부강의 사례금 상한은 누가 정했어?", "52", "16", "2000-01-01", "2018-08-14"),
    ("2021년에 한 학기에 최대 몇 학점까지 들을 수 있었어?", "210", "53", "2000-01-01", "2023-12-29"),
    ("2020년 산업대학원 논문 석사과정 수업연한은 얼마였어?", "210", "23", "2000-01-01", "2024-10-02"),
    ("2022년에 일반휴학 중에 군입대하면 휴학이 어떻게 처리됐어?", "198", "28", "2021-12-27", "2023-11-23"),
    ("2024년 초에 학사운영규정상 휴학기간은 어떻게 정해져 있었어?", "198", "28", "2023-11-23", "2025-02-07"),
    ("2023년 상반기에 건축학부 건축학전공 조기졸업은 몇 학기 이상 등록해야 했어?", "210", "68", "2000-01-01", "2024-05-03"),
]
INST = "Instruct: 질문에 답이 되는 대학 규정 조문을 찾아라\nQuery: "
body = {"model": "qwen3-embedding:0.6b", "input": [INST + q for q, *_ in TESTS]}
req = urllib.request.Request("http://127.0.0.1:11434/api/embed", data=json.dumps(body).encode(),
                             headers={"Content-Type": "application/json"})
with urllib.request.urlopen(req, timeout=600) as r:
    Q = np.array(json.loads(r.read())["embeddings"], dtype=np.float32)
Q /= np.linalg.norm(Q, axis=1, keepdims=True)
S = Q @ V.T

def label(t):
    g = groups[t]
    ds = sorted(x["date"] for x in g)
    span = ds[0] if len(ds) == 1 else f"{ds[0]}~{ds[-1]}({len(ds)}판)"
    return f"{g[0]['reg'].replace('국립금오공과대학교 ','')} 제{g[0]['num']}조({g[0]['title']}) [{span}]"

ok_ver = ok_art = 0
for i, (q, rid, num, s, e) in enumerate(TESTS):
    order = np.argsort(-S[i])
    art = lambda t: any(x["reg_id"] == rid and x["num"] == num for x in groups[t])
    ver = lambda t: any(x["reg_id"] == rid and x["num"] == num and s <= x["date"] < e for x in groups[t])
    r_art = next((k + 1 for k, t in enumerate(order[:50]) if art(t)), None)
    r_ver = next((k + 1 for k, t in enumerate(order[:50]) if ver(t)), None)
    ok_art += r_art is not None and r_art <= 5
    ok_ver += r_ver is not None and r_ver <= 5
    print(f"\nQ{i+1}. {q}")
    print(f"   맞는 조: {r_art or '-'}등 / 맞는 조+맞는 버전: {r_ver or '-'}등")
    for k, t in enumerate(order[:3]):
        print(f"   {k+1}등 {'✔' if ver(t) else ('△' if art(t) else ' ')} {label(t)}")
print(f"\n== 5등 안: 맞는 조 {ok_art}/{len(TESTS)}, 맞는 조+맞는 버전 {ok_ver}/{len(TESTS)}")

# ---- 현행 질문 18개 (어제와 같은 정답 기준 + 현행 버전이어야 정답) ----
CUR = [
    ("휴학 신청은 언제까지 해야 하나요?", "학사운영규정", ["휴학"]),
    ("복수전공을 하려면 어떻게 해야 돼?", "학사운영규정", ["복수전공"]),
    ("직원이 육아휴직을 쓸 수 있는 기간은?", "대학회계직원 인사규정", ["육아휴직"]),
    ("교직원이 선물이나 돈을 받으면 안 되는 경우는?", "행동강령", ["금품"]),
    ("외부에서 강의하고 받을 수 있는 사례금 한도는 얼마야?", "행동강령", ["외부강의"]),
    ("계절학기에 들은 학점도 졸업학점에 포함돼?", "학사운영규정", ["계절", "성적인정"]),
    ("일찍 졸업하려면 어떤 조건이 필요해?", None, ["조기졸업"]),
    ("제적된 학생이 다시 학교에 들어오려면?", None, ["재입학"]),
    ("다른 학과로 옮기고 싶은데 어떻게 해?", None, ["전과"]),
    ("대학원생이 장학금을 받을 수 있는 자격은?", "대학원 장학금", ["장학생의 자격"]),
    ("수강신청은 언제 어떻게 해?", "학사운영규정", ["수강신청"]),
    ("대학회계직원 징계에는 어떤 종류가 있어?", "대학회계직원 인사규정", ["징계의 종류"]),
    ("교수가 연구년을 쓰려면?", "연구년", ["연구년", "자격", "신청"]),
    ("해외 출장은 누가 갈 수 있어?", "국외출장", ["출장자격"]),
    ("당직 근무는 어떻게 편성돼?", "당직", ["당직의 편성"]),
    ("등록금은 언제 내야 해?", None, ["등록금"]),
    ("다른 대학에서 들은 수업 학점을 인정받을 수 있어?", "학점인정", ["학점인정"]),
    ("성적에 이의가 있으면 어떻게 정정해?", None, ["정정", "이의"]),
]
body = {"model": "qwen3-embedding:0.6b", "input": [INST + q for q, *_ in CUR]}
req = urllib.request.Request("http://127.0.0.1:11434/api/embed", data=json.dumps(body).encode(),
                             headers={"Content-Type": "application/json"})
with urllib.request.urlopen(req, timeout=600) as r:
    Q2 = np.array(json.loads(r.read())["embeddings"], dtype=np.float32)
Q2 /= np.linalg.norm(Q2, axis=1, keepdims=True)
S2 = Q2 @ V.T
print("\n\n===== 현행 질문 =====")
c_art = c_ver = c1 = 0
for i, (q, reg, keys) in enumerate(CUR):
    order = np.argsort(-S2[i])
    m = lambda x: (reg is None or reg in x["reg"]) and any(k in x["title"] for k in keys)
    art = lambda t: any(m(x) for x in groups[t])
    ver = lambda t: any(m(x) and x["cur"] for x in groups[t])
    r_art = next((k + 1 for k, t in enumerate(order[:50]) if art(t)), None)
    r_ver = next((k + 1 for k, t in enumerate(order[:50]) if ver(t)), None)
    c_art += r_art is not None and r_art <= 5
    c_ver += r_ver is not None and r_ver <= 5
    c1 += r_ver == 1
    top = order[0]
    print(f"Q{i+1}. {q}  | 맞는 조 {r_art or '-'}등 / 현행판 {r_ver or '-'}등 | 1등: {'현행 ' if any(x['cur'] for x in groups[top]) else '옛판 '}{label(top)}")
print(f"\n== 현행 질문: 현행판 1등 {c1}/{len(CUR)}, 5등 안: 맞는 조 {c_art}/{len(CUR)}, 현행판 {c_ver}/{len(CUR)}")
