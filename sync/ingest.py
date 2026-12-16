"""규정 플랫폼에서 온 생성·개정·폐지를 그래프와 검색에 반영한다 (A안: 본문 HTML / B안: 조·항·호 노드, 둘 다 받음).

  create(data)            새 규정: 그래프에 첫 버전 → 인용 잇기 → 임베딩 → 검색 다시 읽기
  amend(reg_id, data)     개정: 새 버전 추가(직전 버전 연결, 인용 갱신은 graph/update.py) → 임베딩 → 검색
  repeal(reg_id, date)    폐지: 마지막 버전에 폐지 표시, 현행 없앰 → 임베딩 현행 표시 → 검색

반영에 성공한 요청만 받은 그대로 data/incoming/(SYNC_INCOMING_DIR)에 남긴다 (거절된 요청은 안 남김).
한 번에 하나씩만 처리한다 (동시에 두 개가 오면 뒤엣것은 앞엣것이 끝날 때까지 기다림).
"""
import datetime
import json
import os
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "graph"))
sys.path.insert(0, str(ROOT))
from load import ensure_schema, relink  # noqa: E402
from update import add_version  # noqa: E402

from sync.convert import kind, to_doc, validate  # noqa: E402
from sync.embed import update_regulation  # noqa: E402

INCOMING = Path(os.environ.get("SYNC_INCOMING_DIR", ROOT / "data" / "incoming"))
_lock = threading.Lock()
_driver = None


class SyncError(Exception):
    """API가 그대로 돌려줄 오류. status = HTTP 코드"""

    def __init__(self, status, message):
        super().__init__(message)
        self.status, self.message = status, message


def driver():
    global _driver
    if _driver is None:
        from dotenv import load_dotenv
        from neo4j import GraphDatabase
        load_dotenv(ROOT / ".env")
        _driver = GraphDatabase.driver(os.environ["NEO4J_URI"],
                                       auth=(os.environ["NEO4J_USER"], os.environ["NEO4J_PASSWORD"]))
    return _driver


def last_version(dr, reg_id):
    rec = dr.execute_query("MATCH (r:Regulation {reg_id: $r}) RETURN r.id AS id, toString(r.effective_date) AS d, "
                           "r.status AS s ORDER BY d DESC LIMIT 1", r=reg_id).records
    return rec[0] if rec else None


def save_incoming(kind, reg_id, date, data):
    INCOMING.mkdir(parents=True, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    (INCOMING / f"{stamp}_{kind}_{reg_id}@{date}.json").write_text(
        json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def check(data):
    errs = validate(data)
    if errs:
        raise SyncError(422, "양식 오류: " + " / ".join(errs[:5]))
    try:
        datetime.date.fromisoformat(data["effective_date"])
    except ValueError:
        raise SyncError(422, f"개정일이 날짜가 아님: {data['effective_date']}")


def refresh_search(dr, reg_id):
    emb = update_regulation(dr, reg_id)
    try:
        from search.search import reload_index
        reload_index()
    except Exception as e:  # 검색 서버와 다른 프로세스에서 돌릴 때 등
        emb["reload_error"] = f"{type(e).__name__}: {e}"
    return emb


def _put_version(dr, data):
    reg_id, date = data["reg_id"], data["effective_date"]
    doc = to_doc(data)
    meta = {"category": data.get("category"), "department": data.get("department")}
    try:
        add_version(dr, reg_id, date=date, doc=doc, name=data["name"], meta=meta)
    except ValueError as e:  # 개정일 순서, 폐지된 규정
        raise SyncError(409, str(e))
    n = dr.execute_query("MATCH (n:Article) WHERE n.id STARTS WITH $p RETURN count(n) AS c",
                         p=f"{reg_id}@{date}/").records[0]["c"]
    out = {"ok": True, "reg_id": reg_id, "version_id": f"{reg_id}@{date}", "format": kind(data),
           "articles": n, "embedding": refresh_search(dr, reg_id)}
    if kind(data) == "A":  # HTML을 나누다 걸린 것 (번호가 건너뛰었거나 경계를 못 찾음 등) → 플랫폼이 원문 확인
        out["split_issues"] = [f"{i['type']}: {i['text'][:60]}" for i in doc["issues"]][:20]
    return out


def create(data):
    check(data)
    with _lock:
        dr = driver()
        ensure_schema(dr)
        if last_version(dr, data["reg_id"]):
            raise SyncError(409, f"이미 있는 규정 ID: {data['reg_id']} (개정은 /regulations/{data['reg_id']}/versions)")
        out = _put_version(dr, data)
        save_incoming("생성", data["reg_id"], data["effective_date"], data)
        out["message"] = "새 규정 반영 완료"
        return out


def amend(reg_id, data):
    check(data)
    if data["reg_id"] != reg_id:
        raise SyncError(422, f"주소의 규정 ID {reg_id}와 본문의 reg_id {data['reg_id']}가 다름")
    with _lock:
        dr = driver()
        if not last_version(dr, reg_id):
            raise SyncError(404, f"없는 규정 ID: {reg_id} (새 규정은 POST /regulations)")
        out = _put_version(dr, data)
        save_incoming("개정", reg_id, data["effective_date"], data)
        out["message"] = "개정 반영 완료"
        return out


def repeal(reg_id, repealed_date):
    try:
        datetime.date.fromisoformat(repealed_date)
    except ValueError:
        raise SyncError(422, f"폐지일이 날짜가 아님: {repealed_date}")
    with _lock:
        dr = driver()
        last = last_version(dr, reg_id)
        if not last:
            raise SyncError(404, f"없는 규정 ID: {reg_id}")
        if last["s"] == "repealed":
            raise SyncError(409, f"이미 폐지된 규정: {reg_id}")
        if repealed_date < last["d"]:
            raise SyncError(409, f"폐지일 {repealed_date}이 마지막 버전 개정일 {last['d']}보다 빠름")
        relink(dr, reg_id, repealed=True, repealed_date=repealed_date)
        save_incoming("폐지", reg_id, repealed_date, {"repealed_date": repealed_date})
        return {"ok": True, "reg_id": reg_id, "version_id": last["id"], "articles": None,
                "embedding": refresh_search(dr, reg_id), "message": "폐지 반영 완료"}

