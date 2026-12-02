"""RAG 서비스 API 서버.

  POST /ask     {"question": "...", "today": "YYYY-MM-DD"(선택), "k": 5(선택)}
                → {"answer", "citations", "when", "results"}  (service/answer.py의 answer()와 같음)
  GET  /health  → {"status": "ok", "search": "fake" | "real", "search_ready": true | false}

실행 (프로젝트 루트에서. 8000은 검색 서버가 쓰므로 8001)
  uvicorn service.app:app --port 8001
  문서·시험 화면: http://127.0.0.1:8001/docs
"""
import datetime
import logging
import sys
from pathlib import Path

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

sys.path.insert(0, str(Path(__file__).resolve().parent))
from answer import answer  # noqa: E402
from retriever import search_ready, use_fake  # noqa: E402

log = logging.getLogger("service")


app = FastAPI(title="AX 규정 질의응답")


class AskRequest(BaseModel):
    question: str = Field(min_length=1, description="사용자 질문")
    today: datetime.date | None = Field(None, description="오늘 날짜. '작년' 같은 표현의 기준. 없으면 서버 날짜")
    k: int = Field(5, ge=1, le=20, description="검색해서 답변 LLM에 넘길 조문 개수")


@app.get("/health")
def health():
    return {"status": "ok", "search": "fake" if use_fake() else "real", "search_ready": search_ready()}


@app.post("/ask")
def ask(req: AskRequest):
    # async가 아닌 def라서 FastAPI가 스레드풀에서 돌린다 (검색·LLM이 몇 초~수십 초 걸려도 서버가 안 막힘)
    import openai
    try:
        return answer(req.question.strip(), today=req.today.isoformat() if req.today else None, k=req.k)
    except openai.OpenAIError as e:  # 키 없음·잔액 부족·모델 이름 틀림·OpenAI 장애
        log.exception("답변 LLM 오류")
        raise HTTPException(502, f"답변 LLM 오류: {type(e).__name__}") from e
    except RuntimeError as e:  # ANSWER_MODEL 없음 등 설정 문제
        log.exception("설정 오류")
        raise HTTPException(500, str(e)) from e
    except Exception as e:  # 검색 서버가 꺼져 있거나 응답이 늦음
        log.exception("검색 오류")
        raise HTTPException(503, f"검색 오류: {type(e).__name__}") from e
