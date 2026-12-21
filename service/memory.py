"""세션별 대화 기억: 세션(=채팅방) ID → {요약, 최근 대화}.

저장 위치
  DATABASE_URL이 있으면 Postgres (service/db.py). 채팅방과 대화 기록이 서버를 다시 띄워도 남고, 워커가 여럿이어도 같이 본다.
  없으면 서버 프로세스의 메모리(dict). 다시 띄우면 사라지고 워커끼리 못 본다 (시험·개발용).

한 세션에서 LLM에 넘기는 것은 질문·검색에 쓴 질문·답변 글뿐이다. 조문 본문은 길어서 넣지 않는다.
대화가 한도(컨텍스트 창, service/context.py가 모델에 맞춰 정함. 단위 토큰)를 넘으면 오래된 대화를 요약 한 덩어리로 줄이고(압축) 최근 KEEP_RECENT_TURNS개만
원문으로 둔다. DB에는 압축된 대화도 기록으로 그대로 남는다 (LLM에 넘기는 범위에서만 빠진다).
요약 글을 만드는 일(LLM)은 여기서 하지 않고, compress()에 함수로 넘겨받는다.

설정 (환경변수, 루트 .env에 적어도 됨)
  DATABASE_URL         채팅 DB 주소. 예 postgresql://chatbot:chatbot-local@localhost:5432/chatbot. 없으면 메모리에만 둔다
  CONTEXT_WINDOW_SIZE  요약 + 대화 원문의 한도(토큰)를 직접 정한다. 비우면 모델에 맞춰 자동 (service/context.py)
  CONTEXT_WINDOW_CAP   자동일 때의 상한(토큰). 기본 32000
  KEEP_RECENT_TURNS    압축할 때 원문으로 남길 최근 대화 수. 기본 3
  메모리 저장일 때만
  SESSION_TTL_MINUTES  마지막 사용 뒤 이 시간이 지나면 세션을 지운다. 기본 60
  MAX_SESSIONS         동시에 들고 있을 세션 수. 넘으면 가장 오래 안 쓴 것부터 지운다. 기본 1000
"""
import datetime
import os
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TITLE_LEN = 50  # 채팅방 제목 = 첫 질문 앞부분


def _load_env():
    try:
        from dotenv import load_dotenv
        load_dotenv(ROOT / ".env")
    except ImportError:
        pass


def _env_int(name, default):
    _load_env()
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


def window_size():
    """대화 기억 한도 (토큰). 모델에 맞춰 정한다 → service/context.py"""
    import context
    return context.window_tokens()


def tokens(text):
    import context
    return context.count_tokens(text)


def keep_recent():
    return max(1, _env_int("KEEP_RECENT_TURNS", 3))


class AccessDenied(Exception):
    """다른 사용자의 채팅방에 접근하려 했다"""


@dataclass
class Turn:
    question: str    # 사용자가 실제로 친 질문
    standalone: str  # 검색·답변에 쓴 질문 (앞 대화를 반영해 고쳐 쓴 것. 첫 질문이면 question과 같다)
    answer: str
    seq: int = 0     # 방 안에서 몇 번째 대화인지 (1부터)
    citations: list = field(default_factory=list, repr=False)  # 화면에 다시 보여 줄 근거 (메모리 저장에서만 들고 있음)
    when: dict | None = field(default=None, repr=False)

    def size(self):
        """토큰 어림"""
        return tokens(self.question) + tokens(self.answer)


@dataclass
class Session:
    id: str
    user_id: str | None = None
    title: str = ""
    summary: str = ""                           # 압축된 옛 대화
    turns: list = field(default_factory=list)   # 아직 원문으로 남아 있는 대화 (오래된 것부터)
    total_turns: int = 0                        # 압축된 것까지 합친 대화 수
    last_used: float = field(default_factory=time.time)
    created_at: float = field(default_factory=time.time)
    explicit: bool = False                      # POST /chats로 만든 방 (대화가 없어도 목록에 나온다)
    lock: object = field(default_factory=threading.Lock, repr=False)  # 같은 세션 요청은 한 번에 하나씩

    def size(self):
        """토큰 어림"""
        return tokens(self.summary) + sum(t.size() for t in self.turns)


# ── 메모리 저장 ──────────────────────────────────────────────

class MemStore:
    name = "memory"

    def __init__(self):
        self.sessions = {}
        self.lock_ = threading.Lock()

    def _sweep(self, now):
        ttl = _env_int("SESSION_TTL_MINUTES", 60) * 60
        for sid in [sid for sid, s in self.sessions.items() if now - s.last_used > ttl]:
            del self.sessions[sid]
        over = len(self.sessions) - _env_int("MAX_SESSIONS", 1000)
        if over > 0:
            for sid in sorted(self.sessions, key=lambda sid: self.sessions[sid].last_used)[:over]:
                del self.sessions[sid]

    def get(self, session_id, user_id):
        now = time.time()
        with self.lock_:
            self._sweep(now)
            session = self.sessions.get(session_id) if session_id else None
            if session is None:
                session = Session(id=session_id or uuid.uuid4().hex, user_id=user_id)
                self.sessions[session.id] = session
            elif session.user_id is not None and user_id is not None and session.user_id != user_id:
                raise AccessDenied(session.id)
            session.last_used = now
            return session

    def add_turn(self, session, turn, citations, when):
        pass  # Session 객체가 곧 저장소다

    def save_compress(self, session):
        pass

    def create(self, session_id, user_id, title):
        with self.lock_:
            if session_id in self.sessions:
                return False
            self.sessions[session_id] = Session(id=session_id, user_id=user_id, title=title, explicit=True)
            return True

    @staticmethod
    def _info(s):
        ts = lambda t: datetime.datetime.fromtimestamp(t, datetime.timezone.utc)  # noqa: E731
        return {"id": s.id, "user_id": s.user_id, "title": s.title, "total_turns": s.total_turns,
                "created_at": ts(s.created_at), "updated_at": ts(s.last_used)}

    def room(self, session_id):
        with self.lock_:
            s = self.sessions.get(session_id)
        return self._info(s) if s and (s.total_turns or s.explicit) else None

    def rename(self, session_id, title):
        with self.lock_:
            s = self.sessions.get(session_id)
            if s is None:
                return False
            s.title = title
            return True

    def drop(self, session_id):
        with self.lock_:
            return self.sessions.pop(session_id, None) is not None

    def count(self):
        with self.lock_:
            return len(self.sessions)

    def list_rooms(self, user_id=None, limit=50):
        with self.lock_:
            rooms = [s for s in self.sessions.values()
                     if (s.total_turns or s.explicit) and (user_id is None or s.user_id == user_id)]
        rooms.sort(key=lambda s: s.last_used, reverse=True)
        return [self._info(s) for s in rooms[:limit]]

    def messages(self, session_id):
        # 메모리 저장은 압축된 대화의 원문을 남기지 않는다. 남아 있는 것만 돌려준다
        with self.lock_:
            s = self.sessions.get(session_id)
        if s is None:
            return None
        return [{"seq": t.seq, "question": t.question, "standalone": t.standalone, "answer": t.answer,
                 "citations": t.citations, "when": t.when, "created_at": None} for t in s.turns]


# ── Postgres 저장 (service/db.py) ────────────────────────────

class _PgAdapter:
    """db.PgStore를 Session 객체와 이어 준다"""

    def __init__(self, url):
        from db import PgStore
        self.db = PgStore(url)
        self.name = self.db.name

    def get(self, session_id, user_id):
        loaded = self.db.load(session_id) if session_id else None
        if loaded is None:  # 새 방. DB에는 첫 대화를 저장할 때 들어간다
            sid = session_id or uuid.uuid4().hex
            return Session(id=sid, user_id=user_id, lock=self.db.lock(sid))
        room, rows = loaded
        if room["user_id"] is not None and user_id is not None and room["user_id"] != user_id:
            raise AccessDenied(room["id"])
        return Session(id=room["id"], user_id=room["user_id"], title=room["title"], summary=room["summary"],
                       turns=[Turn(r["question"], r["standalone"], r["answer"], r["seq"]) for r in rows],
                       total_turns=room["total_turns"], lock=self.db.lock(room["id"]))

    def add_turn(self, session, turn, citations, when):
        self.db.add_turn(session.id, session.user_id, session.title, session.total_turns, turn, citations, when)

    def save_compress(self, session):
        self.db.save_compress(session.id, session.summary, session.turns[0].seq)

    def create(self, session_id, user_id, title):
        return self.db.create_room(session_id, user_id, title)

    def room(self, session_id):
        return self.db.room(session_id)

    def rename(self, session_id, title):
        return self.db.rename(session_id, title)

    def drop(self, session_id):
        return self.db.drop(session_id)

    def count(self):
        return self.db.count()

    def list_rooms(self, user_id=None, limit=50):
        return self.db.list_rooms(user_id, limit)

    def messages(self, session_id):
        if self.db.load(session_id) is None:
            return None
        return self.db.messages(session_id)


_store = None
_store_init = threading.Lock()


def store():
    global _store
    with _store_init:
        if _store is None:
            _load_env()
            url = os.environ.get("DATABASE_URL")
            _store = _PgAdapter(url) if url else MemStore()
        return _store


def store_name():
    return store().name


# ── 바깥(chat.py, app.py)에서 쓰는 함수 ──────────────────────

def get_session(session_id=None, user_id=None):
    """세션을 찾아 준다. ID가 없거나, 모르는 ID면 새로 만든다.

    모르는 ID는 그 ID 그대로 새 세션이 된다 (화면이 들고 있던 ID를 계속 쓸 수 있게).
    user_id가 다른 사람의 방이면 AccessDenied. 방이나 요청 중 한쪽에 user_id가 없으면 따지지 않는다.

    Postgres 저장일 때 session.lock은 그 방을 잠그는 advisory lock이다. 같은 방 요청이 겹치면
    잠금을 잡은 뒤 get_session을 다시 불러 최신 대화로 이어 가야 한다 (chat.py가 그렇게 한다).
    """
    return store().get(session_id, user_id)


def create_session(user_id=None, title=""):
    """빈 채팅방을 만들고 ID를 돌려준다 (POST /chats)"""
    while True:
        sid = uuid.uuid4().hex
        if store().create(sid, user_id, title[:TITLE_LEN * 2]):
            return sid


def get_room(session_id, user_id=None):
    """방 정보 {id, user_id, title, total_turns, created_at, updated_at}. 없으면 None, 다른 사용자의 방이면 AccessDenied"""
    room = store().room(session_id)
    if room and room["user_id"] is not None and user_id is not None and room["user_id"] != user_id:
        raise AccessDenied(session_id)
    return room


def rename_session(session_id, title):
    return store().rename(session_id, title[:TITLE_LEN * 2])


def drop_session(session_id):
    """세션을 지운다 ('새 대화'). 있었으면 True. DB에서는 대화 기록까지 지워진다"""
    return store().drop(session_id)


def session_count():
    return store().count()


def list_sessions(user_id=None, limit=50):
    """채팅방 목록 (최근에 쓴 것부터). 대화가 하나 이상 저장된 방만"""
    return store().list_rooms(user_id, limit)


def get_messages(session_id):
    """채팅방의 대화 기록. 없는 방이면 None"""
    return store().messages(session_id)


def add_turn(session, question, standalone, answer, citations=None, when=None):
    session.total_turns += 1
    turn = Turn(question, standalone, answer, session.total_turns, citations or [], when)
    if not session.title:
        session.title = question[:TITLE_LEN]
    session.turns.append(turn)
    session.last_used = time.time()
    store().add_turn(session, turn, citations, when)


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
    import context
    session.summary = context.truncate_tokens(summary or session.summary, limit // 2)  # 요약이 창의 절반을 넘지 않게
    session.turns = recent
    store().save_compress(session)
    return True
