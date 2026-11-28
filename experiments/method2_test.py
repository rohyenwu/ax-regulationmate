"""방법 2: LLM이 칸(규정·조·시점·정제된 질문) 뽑기 → 규정 이름 맞추기 → 규정·판으로 좁히기
→ 조 번호 있으면 그 조를 1등, 없으면 좁힌 범위 안에서 임베딩. 같은 20문항, 같은 채점."""
import csv, json, re, sys, time
import numpy as np
sys.path.insert(0, r"C:\code\AX공모전\graph")
from load import norm_name
src = open("route_test2.py", encoding="utf-8").read()
exec(src.split("SCHEMA = ")[0])   # docs, V, groups, post, embed, vers, nxt, LLM, TODAY, INST

exec(open("testset20.py", encoding="utf-8").read())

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

# 규정 이름표
REGS = [(r["reg_id"], r["name"]) for r in csv.DictReader(open(r"C:\code\AX공모전\data\regulations.csv", encoding="utf-8-sig"))]
NORM = {rid: norm_name(n) for rid, n in REGS}
NAME_V = embed([n for _, n in REGS])  # 질문용 지시문이 붙지만 이름끼리 비교라 그대로 씀

def match_reg(name):
    if not name: return None, "없음"
    n = norm_name(name)
    exact = [rid for rid, m in NORM.items() if m == n]
    if exact: return exact[0], "이름"
    part = [rid for rid, m in NORM.items() if n and (n in m or m in n)]
    if len(part) == 1: return part[0], "이름(포함)"
    if part:  # 여러 개면 길이가 가장 비슷한 것
        return min(part, key=lambda r: abs(len(NORM[r]) - len(n))), "이름(포함 여럿)"
    v = embed([name])[0]
    return REGS[int(np.argmax(NAME_V @ v))][0], "임베딩"

SCHEMA = {"type": "object", "properties": {
    "regulation": {"type": ["string", "null"], "description": "질문에 나온 규정 이름. 없으면 null"},
    "article": {"type": ["string", "null"], "description": "조 번호 숫자만 ('5', '5의2'). 없으면 null"},
    "when": {"type": "string", "enum": ["현행", "날짜", "직전", "제정", "과거_모름"]},
    "start": {"type": "string"}, "end": {"type": "string"},
    "query": {"type": "string", "description": "규정에서 쓰는 말로 정리한 핵심 질문"}},
    "required": ["regulation", "article", "when", "query"]}
SYS = (f"오늘은 {TODAY}이다. 대학 규정 질문에서 다음 칸을 뽑아라.\n"
       "- regulation: 질문에 규정 이름이 직접 나오면 그 이름(예: '학칙', '공간관리규정', '행동강령'). 나오지 않으면 null. 추측하지 마라.\n"
       "- article: '제5조'처럼 조 번호가 나오면 숫자만. 없으면 null.\n"
       "- when: 현행(시점 표현 없음, '지금', '요즘', '바뀐') / 날짜(과거 시점을 기간으로 바꿀 수 있음, start~end YYYY-MM-DD; "
       "'2020년'→2020-01-01~2020-12-31, '작년'→작년 1년, '3년 전 봄학기'→그해 3~6월, '2년 전 이맘때'→그해 이번 달) / "
       "직전('개정 전', '바뀌기 전') / 제정('처음 만들어졌을 때') / 과거_모름('예전에는').\n"
       "- query: 규정에서 쓰는 말로 정리한 핵심 질문(예: '월급날'→'보수 지급일').\nJSON만 출력.")

def slots(q):
    out = post("/api/chat", {"model": LLM, "stream": False, "think": False, "format": SCHEMA, "options": {"temperature": 0},
                             "messages": [{"role": "system", "content": SYS}, {"role": "user", "content": q}]})
    return json.loads(out["message"]["content"])

def search2(qvec, r, reg, art, k=50):
    out = []
    if reg and art:  # 조 번호가 있으면 그 조를 바로
        g = [x for x in docs if x["reg_id"] == reg and x["num"] == art and in_scope(x, r)]
        if g: out.append(g)
    S = V @ qvec
    for t in np.argsort(-S):
        g = [x for x in groups[t] if in_scope(x, r) and (reg is None or x["reg_id"] == reg)]
        if g and not (out and g[0]["t"] == out[0][0]["t"]):
            out.append(g)
            if len(out) >= k: break
    return out

def route_ok(r, g):
    if r["when"] != g["when"]: return False
    if g["when"] != "날짜": return True
    return r.get("start", "") <= g["end"] and r.get("end", "") >= g["start"]

QV = embed([t[0] for t in T20])
n1 = n5 = nr = nreg = 0; ts = []
for i, (q, g, gold) in enumerate(T20):
    t0 = time.time(); s = slots(q); ts.append(time.time() - t0)
    reg, how = match_reg(s.get("regulation"))
    ok = route_ok(s, g); nr += ok
    reg_ok = reg is None or reg == gold[0][0]; nreg += reg_ok
    res = search2(QV[i], s, reg, s.get("article"))
    rk = next((k + 1 for k, grp in enumerate(res)
               if any((x["reg_id"], x["num"]) in set(gold) and in_scope(x, g) for x in grp)), None)
    n1 += rk == 1; n5 += rk is not None and rk <= 5
    top = res[0][0] if res else None
    regname = dict(REGS).get(reg, "-").replace("국립금오공과대학교", "").strip() if reg else "-"
    print(f"{i+1}|LLM 규정 '{s.get('regulation')}'→{regname}({how}) {'O' if reg_ok else 'X'}|조 {s.get('article')}|시점 {s['when']} {'O' if ok else 'X'}|"
          f"정답 {rk or '-'}등|1등 {top['reg'].replace('국립금오공과대학교 ','')+' 제'+top['num']+'조' if top else '-'}|{ts[-1]:.0f}초", flush=True)
N = len(T20)
print(f"\n== 방법2: 시점 {nr}/{N}, 규정(틀리게 좁히지 않음) {nreg}/{N}, Recall@1 {n1}/{N} = {n1/N:.2f}, Recall@5 {n5}/{N} = {n5/N:.2f}, LLM 평균 {sum(ts)/N:.1f}초")
