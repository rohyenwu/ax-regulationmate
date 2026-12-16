"""새 개정안(새 버전 하나)을 그래프에 추가한다. 옛 버전은 건드리지 않는다.

사용: python graph/update.py <규정 ID> <data/parsed/새 버전.json> [개정일 YYYY-MM-DD]

하는 일 (docs/그래프설계_2026-11-18.md "새 버전이 들어올 때")
 1. 새 버전 트리를 넣는다.
 2. 직전 버전 → 새 버전 AMENDED_TO, 새 버전만 현행으로 표시한다.
 3. 새 버전 조문 안의 인용을 REFERS_TO로 잇는다.
 4. 다른 규정의 현행 조문이 이 규정을 가리키던 화살표를 새 버전으로 옮긴다
    (옮길 조가 새 버전에 없으면 그 조가 마지막으로 있던 옛 판으로 잇고 is_gone 표시,
    어느 판에도 없으면 unresolved_refs에 남긴다).
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from load import RE_FILE, connect, ensure_schema, load_doc, load_file, regulation_groups, relink  # noqa: E402
from refs import (SOURCE_LABELS, Index, appendix_rows, build_refs, source_rows,  # noqa: E402
                  write_edges, write_unresolved)


def recompute_refs(driver, idx, ids):
    """노드들의 REFERS_TO와 unresolved_refs를 지우고 다시 만든다."""
    ids = list(ids)
    for label in SOURCE_LABELS + ["AppendixTable"]:
        driver.execute_query(
            f"UNWIND $ids AS i MATCH (n:{label} {{id: i}}) OPTIONAL MATCH (n)-[e:REFERS_TO]->() "
            "DELETE e REMOVE n.unresolved_refs", ids=ids)
    rows = source_rows(driver, "AND n.id IN $ids", ids=ids) + appendix_rows(driver, "AND n.id IN $ids", ids=ids)
    edges, unresolved, stats = build_refs(idx, rows)
    write_edges(driver, idx, edges)
    write_unresolved(driver, idx, unresolved)
    return len(edges), stats


def add_version(driver, reg_id, path=None, date=None, doc=None, name=None, meta=None):
    """새 버전 하나 추가. path(파서 결과 파일) 또는 doc(같은 모양 dict, 규정 플랫폼에서 온 것)+date+name.
    meta = {"category": 분류, "department": 관리부서}: None인 칸은 직전 버전 값을 그대로 쓴다."""
    if name is None:
        groups = regulation_groups()
        if reg_id not in groups:
            raise ValueError(f"규정 ID {reg_id}가 목록(data/regulations.csv)에 없음")
        name = groups[reg_id]["name"]
    date = date or RE_FILE.match(Path(path).name).group(2)
    last = driver.execute_query(
        "MATCH (r:Regulation {reg_id: $r}) RETURN toString(r.effective_date) AS d, r.status AS s, "
        "r.category AS category, r.department AS department ORDER BY d DESC LIMIT 1", r=reg_id).records
    meta = dict(meta or {})
    for k in ("category", "department"):
        if meta.get(k) is None and last:
            meta[k] = last[0][k]
    if last and last[0]["d"] >= date:
        raise ValueError(f"새 버전 개정일 {date}이 마지막 버전 {last[0]['d']}보다 늦지 않음 "
                         "(중간에 끼워 넣기는 load.py로 규정 전체를 다시 넣을 것)")
    if last and last[0]["s"] == "repealed":
        raise ValueError("폐지된 규정에는 새 버전을 추가할 수 없음")

    # 1·2. 트리 넣기, 버전 잇기
    if doc is not None:
        load_doc(driver, doc, reg_id, date, name=name, meta=meta)
    else:
        load_file(driver, path, reg_id=reg_id, date=date, name=name, meta=meta)
    relink(driver, reg_id, repealed=False, repealed_date=None)
    new_base = f"{reg_id}@{date}"

    # 3·4. 인용 다시 계산할 노드
    #  - 새 버전의 조문, 직전 버전의 조문(이제 옛 버전이 되어 화살표가 그 시점으로 굳음)
    #  - 다른 규정 중 새 버전 개정일에 현행이던 판(대개 지금 현행)의 조문 가운데
    #    이 규정을 가리키던 것과 못 찾은 인용이 있던 것 → 새 버전으로 옮기거나 새로 찾음
    idx = Index(driver)
    vs = idx.versions[reg_id]
    prev_base = vs[-2][1] if len(vs) >= 2 else None
    live = {b for r, v in idx.versions.items() if r != reg_id for _, b, _, _ in v
            if (e := idx.end_date(r, b)) is None or e >= date}
    targets = {r["id"] for r in driver.execute_query(
        "MATCH (n) WHERE n.id STARTS WITH $p RETURN n.id AS id", p=new_base + "/").records}
    if prev_base:
        targets |= {r["id"] for r in driver.execute_query(
            "MATCH (n)-[:REFERS_TO]->() WHERE n.id STARTS WITH $p RETURN DISTINCT n.id AS id",
            p=prev_base + "/").records}
    others = [r["id"] for r in driver.execute_query(
        "MATCH (s)-[e:REFERS_TO]->(t {reg_id: $r}) WHERE s.reg_id <> $r AND NOT e.is_fixed "
        "RETURN DISTINCT s.id AS id", r=reg_id).records]
    others += [r["id"] for r in driver.execute_query(
        "MATCH (s) WHERE s.reg_id <> $r AND s.unresolved_refs IS NOT NULL RETURN s.id AS id", r=reg_id).records]
    targets |= {i for i in others if i.split("/")[0] in live}
    n, stats = recompute_refs(driver, idx, targets)
    return new_base, n, stats


if __name__ == "__main__":
    reg_id, path = sys.argv[1], sys.argv[2]
    date = sys.argv[3] if len(sys.argv) > 3 else None
    with connect() as driver:
        ensure_schema(driver)
        base, n, stats = add_version(driver, reg_id, path, date)
        print(f"추가: {base}, 다시 계산한 인용 화살표 {n}개 {dict(stats)}")
