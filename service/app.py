"""RAG 서비스 API 서버.

  POST /ask     {"question": "...", "session_id": "..."(선택), "user_id": "..."(선택), "today": "YYYY-MM-DD"(선택), "k": 5(선택)}
                → {"answer", "citations", "when", "results", "session_id", "question_used", "turn"}
                  (service/chat.py의 chat()과 같음. 앞의 네 칸은 service/answer.py의 answer() 그대로)
                session_id 없이 보내면 새 대화가 시작되고 응답에 session_id가 온다.
                그 값을 다음 질문에 넣어 보내면 앞 대화를 기억한 채로 답한다.
                user_id는 웹사이트의 사용자 ID. 채팅방에 함께 저장되고, 다른 사용자의 방이면 403.
                대화는 DATABASE_URL이 있으면 Postgres(chatdb)에, 없으면 서버 메모리에 남는다 (service/memory.py).
  DELETE /session/{session_id}  → {"deleted": true | false}  (대화 기억 지우기 = '새 대화')
  GET  /health  → {"status": "ok", "search": "fake" | "real", "search_ready": true | false,
                   "store": "postgres" | "memory", "sessions": 세션(채팅방) 수,
                   "memory_window": {"window": 대화 기억 한도(토큰), "source": "auto" | "CONTEXT_WINDOW_SIZE", "model", ...}}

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
import context  # noqa: E402
import memory  # noqa: E402
from chat import chat  # noqa: E402
from retriever import search_ready, use_fake  # noqa: E402

log = logging.getLogger("service")


app = FastAPI(title="AX 규정 질의응답")


class AskRequest(BaseModel):
    question: str = Field(min_length=1, description="사용자 질문")
    session_id: str | None = Field(None, min_length=8, max_length=64, pattern=r"^[A-Za-z0-9_-]+$",
                                   description="대화 세션 ID. 앞 응답의 session_id를 넣으면 대화가 이어진다. 없으면 새 대화")
    user_id: str | None = Field(None, min_length=1, max_length=128,
                                description="웹사이트의 사용자 ID (선택). 채팅방에 저장되고, 다른 사용자의 방에는 이어 쓸 수 없다")
    today: datetime.date | None = Field(None, description="오늘 날짜. '작년' 같은 표현의 기준. 없으면 서버 날짜")
    k: int = Field(5, ge=1, le=20, description="검색해서 답변 LLM에 넘길 조문 개수")


@app.get("/health")
def health():
    return {"status": "ok", "search": "fake" if use_fake() else "real", "search_ready": search_ready(),
            "store": memory.store_name(), "sessions": memory.session_count(),
            "memory_window": context.window_info()}


@app.delete("/session/{session_id}")
def delete_session(session_id: str):
    return {"deleted": memory.drop_session(session_id)}


@app.post("/ask")
def ask(req: AskRequest):
    # async가 아닌 def라서 FastAPI가 스레드풀에서 돌린다 (검색·LLM이 몇 초~수십 초 걸려도 서버가 안 막힘)
    import openai
    try:
        return chat(req.question.strip(), session_id=req.session_id, user_id=req.user_id,
                    today=req.today.isoformat() if req.today else None, k=req.k)
    except memory.AccessDenied as e:
        raise HTTPException(403, "다른 사용자의 채팅방입니다") from e
    except openai.OpenAIError as e:  # 키 없음·잔액 부족·모델 이름 틀림·OpenAI 장애
        log.exception("답변 LLM 오류")
        raise HTTPException(502, f"답변 LLM 오류: {type(e).__name__}") from e
    except RuntimeError as e:  # ANSWER_MODEL 없음 등 설정 문제
        log.exception("설정 오류")
        raise HTTPException(500, str(e)) from e
    except Exception as e:  # 검색 서버가 꺼져 있거나 응답이 늦음
        log.exception("검색 오류")
        raise HTTPException(503, f"검색 오류: {type(e).__name__}") from e
