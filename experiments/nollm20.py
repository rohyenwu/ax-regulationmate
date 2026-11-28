"""같은 20문항, LLM 없이(시점 판단 없이) 모든 판에서 임베딩 검색. 정답 = 정답 시점 판의 정답 조가 든 결과 한 줄."""
src = open("route_test2.py", encoding="utf-8").read()
exec(src.split("# (질문, 기대 판단")[0])
exec(open("testset20.py", encoding="utf-8").read())
ALL = {"when": "전부"}
_orig = in_scope
def in_scope(d, r):
    return True if r["when"] == "전부" else _orig(d, r)
QV = embed([t[0] for t in T20])
n1 = n5 = 0
for i, (q, g, gold) in enumerate(T20):
    res = search(QV[i], ALL)
    rk = next((k + 1 for k, grp in enumerate(res)
               if any((x["reg_id"], x["num"]) in set(gold) and _orig(x, g) for x in grp)), None)
    n1 += rk == 1; n5 += rk is not None and rk <= 5
    top = res[0]; ds = sorted(x["date"] for x in top)
    print(f"{i+1}|정답 {rk or '-'}등|1등 {top[0]['reg'].replace('국립금오공과대학교 ','')} 제{top[0]['num']}조 [{ds[0]}~{ds[-1]}]")
print(f"== LLM 없이: Recall@1 {n1}/20 = {n1/20:.2f}, Recall@5 {n5}/20 = {n5/20:.2f}")
