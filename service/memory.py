"""세션별 대화 기억: 세션 ID → {요약, 최근 대화}.

서버 프로세스의 메모리(dict)에만 둔다. 서버를 다시 띄우면 사라지고, 워커를 여러 개 띄우면 서로 못 본다
(uvicorn 기본값인 워커 1개 기준). 오래 남겨야 하면 이 파일의 저장 부분만 DB로 바꾸면 된다.

한 세션에 남기는 것은 질문·검색에 쓴 질문·답변 글뿐이다. 조문 본문은 길어서 넣지 않는다.
대화가 CONTEXT_WINDOW_SIZE를 넘으면 오래된 대화를 요약 한 덩어리로 줄이고(압축) 최근 KEEP_RECENT_TURNS개만
원문으로 둔다. 요약 글을 만드는 일(LLM)은 여기서 하지 않고, compress()에 함수로 넘겨받는다.

설정 (환경변수, 루트 .env에 적어도 됨)
  CONTEXT_WINDOW_SIZE  요약 + 대화 원문의 글자 수 한도. 기본 4000 (한국어는 글자 수가 토큰 수와 비슷하다)
  KEEP_RECENT_TURNS    압축할 때 원문으로 남길 최근 대화 수. 기본 3
  SESSION_TTL_MINUTES  마지막 사용 뒤 이 시간이 지나면 세션을 지운다. 기본 60
  MAX_SESSIONS         동시에 들고 있을 세션 수. 넘으면 가장 오래 안 쓴 것부터 지운다. 기본 1000
"""
import os
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _env_int(name, default):
    try:
        from dotenv import load_dotenv
        load_dotenv(ROOT / ".env")
    except ImportError:
        pass
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


def window_size():
    return _env_int("CONTEXT_WINDOW_SIZE", 4000)


def keep_recent():
    return max(1, _env_int("KEEP_RECENT_TURNS", 3))


@dataclass
class Turn:
    question: str    # 사용자가 실제로 친 질문
    standalone: str  # 검색·답변에 쓴 질문 (앞 대화를 반영해 고쳐 쓴 것. 첫 질문이면 question과 같다)
    answer: str

    def size(self):
        return len(self.question) + len(self.answer)


@dataclass
class Session:
    id: str
    summary: str = ""                           # 압축된 옛 대화
    turns: list = field(default_factory=list)   # 아직 원문으로 남아 있는 대화 (오래된 것부터)
    total_turns: int = 0                        # 압축된 것까지 합친 대화 수
    last_used: float = field(default_factory=time.time)
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)  # 같은 세션 요청은 한 번에 하나씩

    def size(self):
        return len(self.summary) + sum(t.size() for t in self.turns)


_sessions = {}
_store_lock = threading.Lock()


def _sweep(now):
    """오래 안 쓴 세션과 넘치는 세션을 지운다. _store_lock을 잡고 부른다"""
    ttl = _env_int("SESSION_TTL_MINUTES", 60) * 60
    for sid in [sid for sid, s in _sessions.items() if now - s.last_used > ttl]:
        del _sessions[sid]
    over = len(_sessions) - _env_int("MAX_SESSIONS", 1000)
    if over > 0:
        for sid in sorted(_sessions, key=lambda sid: _sessions[sid].last_used)[:over]:
            del _sessions[sid]


def get_session(session_id=None):
    """세션을 찾아 준다. ID가 없거나, 모르는 ID(만료됐거나 서버가 다시 떴다)면 새로 만든다.

    모르는 ID는 그 ID 그대로 새 세션이 된다 (화면이 들고 있던 ID를 계속 쓸 수 있게).
    """
    now = time.time()
    with _store_lock:
        _sweep(now)
        session = _sessions.get(session_id) if session_id else None
        if session is None:
            session = Session(id=session_id or uuid.uuid4().hex)
            _sessions[session.id] = session
        session.last_used = now
        return session


def drop_session(session_id):
    """세션을 지운다 ('새 대화'). 있었으면 True"""
    with _store_lock:
        return _sessions.pop(session_id, None) is not None


def session_count():
    with _store_lock:
        return len(_sessions)


def add_turn(session, question, standalone, answer):
    session.turns.append(Turn(question, standalone, answer))
    session.total_turns += 1
    session.last_used = time.time()


def compress(session, summarize):
    """대화가 한도를 넘었으면 최근 것만 남기고 나머지를 요약에 합친다. 압축했으면 True.

    summarize(지금까지의 요약, [합칠 Turn들]) → 새 요약 글.
    요약이 실패하면(예외·빈 글) 합치려던 대화는 그냥 버린다. 대화가 끝없이 불어나는 것보다 낫다.
    """
    limit = window_size()
    if session.size() <= limit or len(session.turns) <= 1:
        return False
    keep = min(keep_recent(), len(session.turns) - 1)  # 적어도 1개는 요약으로 넘긴다
    old, recent = session.turns[:-keep], session.turns[-keep:]
    try:
        summary = (summarize(session.summary, old) or "").strip()
    except Exception:  # LLM 장애 등. 이번 답변은 이미 나갔으므로 요청을 실패시키지 않는다
        summary = ""
    session.summary = (summary or session.summary)[:limit // 2]  # 요약이 창의 절반을 넘지 않게
    session.turns = recent
    return True
