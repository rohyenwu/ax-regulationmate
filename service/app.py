"""RAG 서비스 API 서버.

채팅 화면용 (명세: service/API.md)
  POST   /chats                      빈 채팅방 만들기
  GET    /chats?user_id=             채팅방 목록
  GET    /chats/{chat_id}            채팅방 정보 + 대화 기록
  POST   /chats/{chat_id}/messages   질문 보내고 답 받기
  PATCH  /chats/{chat_id}            제목 바꾸기
  DELETE /chats/{chat_id}            채팅방 지우기

한 번에 묻고 답하기 (MCP·실험용, 채팅방 없이도 됨)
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
from pathlib import Path as FilePath

from fastapi import FastAPI, HTTPException, Path, Query
from pydantic import BaseModel, Field

sys.path.insert(0, str(FilePath(__file__).resolve().parent))
import context  # noqa: E402
import memory  # noqa: E402
from answer import NO_RESULT, REFUSED  # noqa: E402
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


def _run_chat(question, session_id, user_id, today, k):
    """chat()을 부르고 오류를 HTTP 상태로 바꾼다. /ask와 POST /chats/{id}/messages가 같이 쓴다"""
    import openai
    try:
        return chat(question.strip(), session_id=session_id, user_id=user_id,
                    today=today.isoformat() if today else None, k=k)
    except memory.AccessDenied as e:
        raise HTTPException(403, "다른 사용자의 채팅방입니다") from e
    except openai.OpenAIError as e:  # 키 없음·잔액 부족·모델 이름 틀림·LLM 장애
        log.exception("답변 LLM 오류")
        raise HTTPException(502, f"답변 LLM 오류: {type(e).__name__}") from e
    except RuntimeError as e:  # ANSWER_MODEL 없음 등 설정 문제
        log.exception("설정 오류")
        raise HTTPException(500, str(e)) from e
    except Exception as e:  # 검색 서버가 꺼져 있거나 응답이 늦음
        log.exception("검색 오류")
        raise HTTPException(503, f"검색 오류: {type(e).__name__}") from e


@app.post("/ask")
def ask(req: AskRequest):
    # async가 아닌 def라서 FastAPI가 스레드풀에서 돌린다 (검색·LLM이 몇 초~수십 초 걸려도 서버가 안 막힘)
    return _run_chat(req.question, req.session_id, req.user_id, req.today, req.k)


# ── 채팅 API (화면용): 채팅방 = 대화 세션. 명세는 service/API.md ──────────────────

CHAT_ID = Path(..., min_length=8, max_length=64, pattern=r"^[A-Za-z0-9_-]+$", description="채팅방 ID")
USER_ID_Q = Query(None, min_length=1, max_length=128, description="웹사이트의 사용자 ID. 주면 그 사용자의 방만 다룬다")


class ChatCreate(BaseModel):
    user_id: str | None = Field(None, min_length=1, max_length=128, description="웹사이트의 사용자 ID (선택)")
    title: str = Field("", max_length=100, description="방 제목. 비우면 첫 질문 앞부분이 제목이 된다")


class ChatRename(BaseModel):
    title: str = Field(min_length=1, max_length=100)


class MessageRequest(BaseModel):
    question: str = Field(min_length=1, description="사용자 질문")
    user_id: str | None = Field(None, min_length=1, max_length=128, description="웹사이트의 사용자 ID (선택)")
    today: datetime.date | None = Field(None, description="오늘 날짜. '작년' 같은 표현의 기준. 없으면 서버 날짜")
    k: int = Field(5, ge=1, le=20, description="검색해서 답변 LLM에 넘길 조문 개수")


class Room(BaseModel):
    id: str
    user_id: str | None
    title: str
    total_turns: int = Field(description="저장된 대화(질문·답변 한 쌍) 수")
    created_at: datetime.datetime
    updated_at: datetime.datetime


class Message(BaseModel):
    seq: int = Field(description="방 안에서 몇 번째 대화인지 (1부터)")
    question: str = Field(description="사용자가 친 질문")
    question_used: str = Field(description="검색·답변에 실제로 쓴 질문 (후속 질문이면 앞 대화를 반영해 고쳐 쓴 것)")
    answer: str = Field(description="답변. 근거 조문 번호가 [1]처럼 붙어 있다")
    citations: list[dict] = Field(description="답변의 [n]이 가리키는 근거 조문")
    when: dict | None = Field(description="검색한 시점 (예: {\"when\": \"현행\"})")
    created_at: datetime.datetime | None


class ChatDetail(Room):
    messages: list[Message] = Field(description="대화 기록 전체, 오래된 것부터")


class MessageReply(BaseModel):
    chat_id: str
    saved: bool = Field(description="대화가 방에 저장됐는지. 관련 조문을 못 찾았거나 답을 못 만들면 false (기록에 남지 않음)")
    message: Message = Field(description="이번 질문과 답변. saved가 false면 seq는 0")
    results: list[dict] = Field(description="검색 결과 전체 (조문 원문 펼쳐 보기용). citations의 n은 여기의 rank와 같다")


def _room_or_404(chat_id, user_id):
    try:
        room = memory.get_room(chat_id, user_id)
    except memory.AccessDenied as e:
        raise HTTPException(403, "다른 사용자의 채팅방입니다") from e
    if room is None:
        raise HTTPException(404, "없는 채팅방입니다")
    return room


def _message(row):
    return {"seq": row["seq"], "question": row["question"], "question_used": row["standalone"],
            "answer": row["answer"], "citations": row.get("citations") or [], "when": row.get("when"),
            "created_at": row.get("created_at")}


@app.post("/chats", response_model=Room, status_code=201, tags=["chats"])
def create_chat(req: ChatCreate):
    """빈 채팅방을 만든다 ('새 대화' 버튼). 대화는 POST /chats/{chat_id}/messages로 보낸다"""
    chat_id = memory.create_session(req.user_id, req.title.strip())
    return memory.get_room(chat_id)


@app.get("/chats", response_model=list[Room], tags=["chats"])
def list_chats(user_id: str | None = USER_ID_Q, limit: int = Query(50, ge=1, le=200)):
    """채팅방 목록, 최근에 쓴 것부터. user_id를 주면 그 사용자의 방만"""
    return memory.list_sessions(user_id, limit)


@app.get("/chats/{chat_id}", response_model=ChatDetail, tags=["chats"])
def get_chat(chat_id: str = CHAT_ID, user_id: str | None = USER_ID_Q):
    """채팅방 정보와 대화 기록 전체 (압축돼서 LLM에 안 넘어가는 옛 대화도 포함)"""
    room = _room_or_404(chat_id, user_id)
    return {**room, "messages": [_message(r) for r in memory.get_messages(chat_id) or []]}


@app.post("/chats/{chat_id}/messages", response_model=MessageReply, tags=["chats"])
def send_message(req: MessageRequest, chat_id: str = CHAT_ID):
    """질문을 보내고 답을 받는다. 앞 대화를 기억해서 후속 질문("그럼 대학원생은?")에도 답한다.
    검색 + LLM이라 몇 초~수십 초 걸린다."""
    _room_or_404(chat_id, req.user_id)
    out = _run_chat(req.question, chat_id, req.user_id, req.today, req.k)
    saved = out["answer"] not in (NO_RESULT, REFUSED)
    message = {"seq": out["turn"] if saved else 0, "question": req.question.strip(), "standalone": out["question_used"],
               "answer": out["answer"], "citations": out["citations"], "when": out["when"],
               "created_at": datetime.datetime.now(datetime.timezone.utc)}
    return {"chat_id": chat_id, "saved": saved, "message": _message(message), "results": out["results"]}


@app.patch("/chats/{chat_id}", response_model=Room, tags=["chats"])
def rename_chat(req: ChatRename, chat_id: str = CHAT_ID, user_id: str | None = USER_ID_Q):
    """채팅방 제목을 바꾼다"""
    _room_or_404(chat_id, user_id)
    memory.rename_session(chat_id, req.title.strip())
    return memory.get_room(chat_id)


@app.delete("/chats/{chat_id}", status_code=204, tags=["chats"])
def delete_chat(chat_id: str = CHAT_ID, user_id: str | None = USER_ID_Q):
    """채팅방과 대화 기록을 지운다. 되돌릴 수 없다"""
    _room_or_404(chat_id, user_id)
    memory.drop_session(chat_id)
