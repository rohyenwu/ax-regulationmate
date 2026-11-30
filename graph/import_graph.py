"""graph/export_graph.py로 내보낸 파일을 빈 Neo4j에 다시 채운다. (Docker search 컨테이너가 처음 켜질 때 씀)

사용: python graph/import_graph.py data/release/graph.jsonl.gz
      (접속 정보는 환경변수 NEO4J_URI / NEO4J_USER / NEO4J_PASSWORD)
"""
import datetime
import gzip
import json
import os
import sys
from collections import defaultdict

from neo4j import GraphDatabase

DATE_KEYS = {"date", "effective_date", "repealed_date"}
LABELS = ["Regulation", "Article", "Paragraph", "Item", "SubItem", "SubSubItem",
          "Addendum", "AddendumArticle", "AppendixTable", "AppendixForm"]
BATCH = 5000


def fix(p):
    return {k: datetime.date.fromisoformat(v) if k in DATE_KEYS and isinstance(v, str) else v for k, v in p.items()}


def ensure_schema(driver):
    """graph/load.py ensure_schema와 같은 제약·인덱스"""
    for label in LABELS:
        driver.execute_query(f"CREATE CONSTRAINT {label.lower()}_id IF NOT EXISTS FOR (n:{label}) REQUIRE n.id IS UNIQUE")
        driver.execute_query(f"CREATE INDEX {label.lower()}_reg IF NOT EXISTS FOR (n:{label}) ON (n.reg_id)")
    driver.execute_query("CREATE INDEX article_reg_num IF NOT EXISTS FOR (n:Article) ON (n.reg_id, n.num)")
    driver.execute_query("CALL db.awaitIndexes(300)")


def node_count(driver):
    return driver.execute_query("MATCH (n) RETURN count(n) AS c").records[0]["c"]


def import_graph(driver, path, log=print):
    ensure_schema(driver)
    nodes, rels = defaultdict(list), defaultdict(list)
    with gzip.open(path, "rt", encoding="utf-8") as f:
        for line in f:
            x = json.loads(line)
            if "n" in x:
                nodes[x["n"]].append(fix(x["p"]))
            else:
                rels[(x["r"], x["a"][0], x["b"][0])].append({"a": x["a"][1], "b": x["b"][1], "p": fix(x["p"])})
    for label, rows in nodes.items():
        for i in range(0, len(rows), BATCH):
            driver.execute_query(f"UNWIND $rows AS p CREATE (n:{label}) SET n = p", rows=rows[i:i + BATCH])
        log(f"  {label} {len(rows)}개")
    for (typ, la, lb), rows in rels.items():
        for i in range(0, len(rows), BATCH):
            driver.execute_query(f"UNWIND $rows AS r MATCH (a:{la} {{id: r.a}}) MATCH (b:{lb} {{id: r.b}}) "
                                 f"CREATE (a)-[e:{typ}]->(b) SET e = r.p", rows=rows[i:i + BATCH])
    log(f"  간선 {sum(len(v) for v in rels.values())}개")


if __name__ == "__main__":
    drv = GraphDatabase.driver(os.environ["NEO4J_URI"], auth=(os.environ["NEO4J_USER"], os.environ["NEO4J_PASSWORD"]))
    import_graph(drv, sys.argv[1])
    print("노드", node_count(drv))
