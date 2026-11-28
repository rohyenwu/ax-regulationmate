"""20문항 시험: LLM 라우팅 → 그 범위 안 임베딩 검색. 정답 = 정답 시점 판의 정답 조가 들어 있는 결과 한 줄 (정답 1개)."""
import time
src = open("route_test2.py", encoding="utf-8").read()
exec(src.split("# (질문, 기대 판단")[0])
exec(open("testset20.py", encoding="utf-8").read())

def route_ok(r, g):
    if r["when"] != g["when"]: return False
    if g["when"] != "날짜": return True
    return r.get("start", "") <= g["end"] and r.get("end", "") >= g["start"]

QV = embed([t[0] for t in T20])
n1 = n5 = nr = 0; ts = []
for i, (q, g, gold) in enumerate(T20):
    t = time.time(); r = route(q); ts.append(time.time() - t)
    ok = route_ok(r, g); nr += ok
    res = search(QV[i], r)
    rk = next((k + 1 for k, grp in enumerate(res)
               if any((x["reg_id"], x["num"]) in set(gold) and in_scope(x, g) for x in grp)), None)
    n1 += rk == 1; n5 += rk is not None and rk <= 5
    top = res[0][0]
    print(f"{i+1}|{q}|LLM {r}|{'O' if ok else 'X'}|정답 {rk or '-'}등|1등 {top['reg'].replace('국립금오공과대학교 ','')} 제{top['num']}조({top['title']})|{ts[-1]:.0f}초", flush=True)
N = len(T20)
print(f"\n== LLM 판단 {nr}/{N}, Recall@1 {n1}/{N} = {n1/N:.2f}, Recall@5 {n5}/{N} = {n5/N:.2f}, LLM 평균 {sum(ts)/N:.1f}초")
