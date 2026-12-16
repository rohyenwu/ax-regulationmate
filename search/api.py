"""search()를 HTTP API로 연다.

  POST /search   {"question": "...", "today": "2026-11-29", "k": 5}  →  search() 결과 JSON
  GET  /health   → {"ok": true}
  + 규정 동기화 (sync/api.py): POST /regulations, /regulations/{reg_id}/versions, /regulations/{reg_id}/repeal

실행: uvicorn search.api:app --host 0.0.0.0 --port 8000   (프로젝트 루트에서)
"""
from typing import Optional

from fastapi import FastAPI
from pydantic import BaseModel, Field

from search.search import search
from sync.api import router as sync_router

app = FastAPI(title="규정 검색 API", version="0.2")
app.include_router(sync_router)


class Query(BaseModel):
    question: str = Field(..., description="사용자 질문", examples=["2021년에 학교 유료주차장은 몇 시부터 몇 시까지 운영했어?"])
    today: Optional[str] = Field(None, description="오늘 날짜 YYYY-MM-DD. 없으면 서버 날짜", examples=["2026-11-29"])
    k: int = Field(5, ge=1, le=20, description="돌려받을 조문 개수")


@app.post("/search")
def post_search(q: Query):
    return search(q.question, q.today, q.k)


@app.get("/health")
def health():
    return {"ok": True}
