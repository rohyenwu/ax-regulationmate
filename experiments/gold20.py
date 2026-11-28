src = open("route_test2.py", encoding="utf-8").read()
exec(src.split("QV = embed")[0].split("# (질문, 기대 판단")[0])
exec(open("testset20.py", encoding="utf-8").read())
for i, (q, g, gold) in enumerate(T20):
    out = []
    for rid, num in gold:
        hits = sorted({(x["date"], x["title"], x["reg"]) for x in docs if x["reg_id"] == rid and x["num"] == num and in_scope(x, g)})
        out.append(f"{hits[0][2].replace('국립금오공과대학교 ','') if hits else rid} 제{num}조({hits[0][1] if hits else '?'}) : {', '.join(h[0] for h in hits) or '없음!'}")
    print(f"{i+1} | " + " ; ".join(out))
