"""그래프 전체를 파일 하나로 내보낸다 (Docker의 Neo4j에 다시 채우는 용도).

사용: python graph/export_graph.py   →  data/release/graph.jsonl.gz

DB 저장 형식(Enterprise block 등)이나 버전과 상관없이 옮길 수 있게 덤프 대신 JSON으로 내보낸다.
한 줄 = 노드 {"n": 라벨, "p": 속성} 또는 간선 {"r": 종류, "a": [라벨, id], "b": [라벨, id], "p": 속성}.
날짜는 "YYYY-MM-DD" 문자열로 쓰고, 다시 넣을 때 graph/import_graph.py가 날짜로 바꾼다.
"""
import gzip
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from load import connect  # noqa: E402

OUT = Path(__file__).resolve().parent.parent / "data" / "release" / "graph.jsonl.gz"


def plain(v):
    return v.iso_format() if hasattr(v, "iso_format") else v


def props(p):
    return {k: plain(v) for k, v in p.items()}


def main():
    OUT.parent.mkdir(parents=True, exist_ok=True)
    n_nodes = n_rels = 0
    with connect() as dr, gzip.open(OUT, "wt", encoding="utf-8") as f:
        with dr.session() as s:
            for r in s.run("MATCH (n) RETURN labels(n)[0] AS l, properties(n) AS p"):
                f.write(json.dumps({"n": r["l"], "p": props(r["p"])}, ensure_ascii=False) + "\n")
                n_nodes += 1
            for r in s.run("MATCH (a)-[e]->(b) RETURN type(e) AS t, labels(a)[0] AS la, a.id AS a, "
                           "labels(b)[0] AS lb, b.id AS b, properties(e) AS p"):
                f.write(json.dumps({"r": r["t"], "a": [r["la"], r["a"]], "b": [r["lb"], r["b"]],
                                    "p": props(r["p"])}, ensure_ascii=False) + "\n")
                n_rels += 1
    print(f"노드 {n_nodes}개, 간선 {n_rels}개 → {OUT} ({OUT.stat().st_size / 1e6:.1f}MB)")


if __name__ == "__main__":
    main()
