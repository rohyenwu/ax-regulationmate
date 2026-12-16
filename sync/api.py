"""규정 동기화 API (B안). 명세: sync/받는양식_초안.md, 양식: sync/B안_schema.json

  POST /regulations                    새 규정 생성   (본문: B안 JSON)
  POST /regulations/{reg_id}/versions  기존 규정 개정 (본문: B안 JSON, 개정된 전문 전체)
  POST /regulations/{reg_id}/repeal    규정 폐지      (본문: {"repealed_date": "YYYY-MM-DD"})

검색 API(search/api.py)에 붙여서 같은 서버(포트 8000)로 띄운다 → 반영하면 검색도 바로 새 임베딩을 읽는다.
"""
from fastapi import APIRouter, Body, HTTPException
from pydantic import BaseModel, Field

from sync import ingest

router = APIRouter(tags=["규정 동기화"])

EXAMPLE = {"reg_id": "53", "name": "국립금오공과대학교 교통관리규정", "effective_date": "2026-12-01",
           "body": [{"unit": "조", "num": "1", "title": "목적", "text": "이 규정은 …", "deleted": False,
                     "children": []}]}


class Repeal(BaseModel):
    repealed_date: str = Field(..., pattern=r"^\d{4}-\d{2}-\d{2}$", description="폐지일 YYYY-MM-DD",
                               examples=["2026-12-01"])


def run(fn, *args):
    try:
        return fn(*args)
    except ingest.SyncError as e:
        raise HTTPException(e.status, e.message) from e


@router.post("/regulations")
def create_regulation(data: dict = Body(..., examples=[EXAMPLE])):
    """새 규정 생성. reg_id는 아직 없는 번호여야 한다."""
    return run(ingest.create, data)


@router.post("/regulations/{reg_id}/versions")
def add_version(reg_id: str, data: dict = Body(..., examples=[EXAMPLE])):
    """기존 규정 개정. 개정일이 마지막 버전보다 늦어야 하고, 폐지된 규정에는 안 된다."""
    return run(ingest.amend, reg_id, data)


@router.post("/regulations/{reg_id}/repeal")
def repeal_regulation(reg_id: str, body: Repeal):
    """규정 폐지. 옛 버전은 그대로 남고 현행만 없어진다."""
    return run(ingest.repeal, reg_id, body.repealed_date)
