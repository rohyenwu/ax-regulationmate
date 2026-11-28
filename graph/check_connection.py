"""Neo4j 연결 확인. 사용: python graph/check_connection.py"""
import os

from dotenv import load_dotenv
from neo4j import GraphDatabase

load_dotenv()
driver = GraphDatabase.driver(os.environ["NEO4J_URI"],
                              auth=(os.environ["NEO4J_USER"], os.environ["NEO4J_PASSWORD"]))
with driver:
    driver.verify_connectivity()
    rec = driver.execute_query(
        "CALL dbms.components() YIELD name, versions, edition RETURN name, versions[0] AS v, edition").records[0]
    nodes = driver.execute_query("MATCH (n) RETURN count(n) AS c").records[0]["c"]
    try:
        apoc = driver.execute_query("RETURN apoc.version() AS v").records[0]["v"]
    except Exception:
        apoc = "없음"
    print(f"연결 성공: {rec['name']} {rec['v']} ({rec['edition']}), APOC {apoc}, 노드 {nodes}개")
