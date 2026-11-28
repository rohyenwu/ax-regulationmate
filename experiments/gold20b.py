"""정답 판 = 그 시점 판과 조 글이 똑같은 판 전부"""
src = open("route_test2.py", encoding="utf-8").read()
exec(src.split("# (질문, 기대 판단")[0])
exec(open("testset20.py", encoding="utf-8").read())
def span(ds):
    ds = sorted(ds)
    return ds[0] if len(ds) == 1 else f"{ds[0]} ~ {ds[-1]} ({len(ds)}판)"
for i, (q, g, gold) in enumerate(T20):
    for rid, num in gold:
        same = {x["t"] for x in docs if x["reg_id"] == rid and x["num"] == num and in_scope(x, g)}
        ds = [x["date"] for x in docs if x["reg_id"] == rid and x["num"] == num and x["t"] in same]
        allv = len({x["date"] for x in docs if x["reg_id"] == rid and x["num"] == num})
        print(f"{i+1} | {span(ds)} | 그 조가 있는 판 전체 {allv}개")
