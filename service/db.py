"""채팅방·대화 기록을 Postgres에 저장한다 (service/memory.py가 DATABASE_URL이 있을 때 쓴다).

DB는 docker compose의 chatdb 컨테이너 (docker compose up -d chatdb). 테이블은 처음 접속할 때 스스로 만든다.
  DATABASE_URL=postgresql://chatbot:비밀번호@localhost:5432/chatbot   (비밀번호는 .env의 CHAT_DB_PASSWORD, 기본 chatbot-local)

테이블
  chat_rooms     채팅방 하나 = 대화 세션 하나. id는 API의 session_id와 같다
                 user_id(웹사이트의 사용자 ID, 없을 수 있음), title(첫 질문 앞부분), summary(압축된 옛 대화), total_turns
  chat_messages  질문·답변 한 쌍 = 한 줄. seq는 방 안에서 1부터
                 citations·search_when은 화면에 근거를 다시 보여 줄 때 쓴다
                 in_context: LLM에 원문으로 넘기는 대화면 true. 압축돼서 summary로 들어가면 false (기록은 지우지 않는다)

채팅방은 POST /chats(create_room)로 미리 만들거나, /ask처럼 첫 대화가 저장될 때 만든다.
/ask로 질문만 하고 답을 못 받은 방은 DB에 남지 않는다.
"""
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

SCHEMA = """
CREATE TABLE IF NOT EXISTS chat_rooms (
    id          TEXT PRIMARY KEY,
    user_id     TEXT,
    title       TEXT NOT NULL DEFAULT '',
    summary     TEXT NOT NULL DEFAULT '',
    total_turns INT  NOT NULL DEFAULT 0,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS chat_rooms_user_updated ON chat_rooms (user_id, updated_at DESC);
CREATE TABLE IF NOT EXISTS chat_messages (
    id           BIGSERIAL PRIMARY KEY,
    room_id      TEXT NOT NULL REFERENCES chat_rooms(id) ON DELETE CASCADE,
    seq          INT  NOT NULL,
    question     TEXT NOT NULL,
    standalone   TEXT NOT NULL,
    answer       TEXT NOT NULL,
    citations    JSONB NOT NULL DEFAULT '[]',
    search_when  JSONB,
    in_context   BOOLEAN NOT NULL DEFAULT TRUE,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (room_id, seq)
);
"""


class _AdvisoryLock:
    """같은 채팅방 요청을 한 번에 하나씩 (서버 워커가 여러 개여도). Postgres advisory lock을 쓴다"""

    def __init__(self, pool, room_id):
        self.pool, self.room_id, self.conn = pool, room_id, None

    def __enter__(self):
        self.conn = self.pool.getconn()
        self.conn.execute("SELECT pg_advisory_lock(hashtext(%s))", (self.room_id,))
        return self

    def __exit__(self, *exc):
        try:
            self.conn.execute("SELECT pg_advisory_unlock(hashtext(%s))", (self.room_id,))
        finally:
            self.pool.putconn(self.conn)
            self.conn = None


class PgStore:
    name = "postgres"

    def __init__(self, url):
        self.pool = ConnectionPool(url, min_size=1, max_size=10, open=True,
                                   kwargs={"row_factory": dict_row, "autocommit": True})
        with self.pool.connection() as c:
            c.execute(SCHEMA)

    def lock(self, room_id):
        return _AdvisoryLock(self.pool, room_id)

    def load(self, room_id):
        """방 정보 + LLM에 넘길 대화(in_context). 없으면 None"""
        with self.pool.connection() as c:
            room = c.execute("SELECT * FROM chat_rooms WHERE id = %s", (room_id,)).fetchone()
            if room is None:
                return None
            turns = c.execute(
                "SELECT seq, question, standalone, answer FROM chat_messages"
                " WHERE room_id = %s AND in_context ORDER BY seq", (room_id,)).fetchall()
        return room, turns

    def add_turn(self, room_id, user_id, title, total_turns, turn, citations, when):
        with self.pool.connection() as c, c.transaction():
            c.execute(
                "INSERT INTO chat_rooms (id, user_id, title, total_turns) VALUES (%s, %s, %s, %s)"
                " ON CONFLICT (id) DO UPDATE SET total_turns = EXCLUDED.total_turns, updated_at = now(),"
                " title = CASE WHEN chat_rooms.title = '' THEN EXCLUDED.title ELSE chat_rooms.title END",
                (room_id, user_id, title, total_turns))
            c.execute(
                "INSERT INTO chat_messages (room_id, seq, question, standalone, answer, citations, search_when)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (room_id, turn.seq, turn.question, turn.standalone, turn.answer,
                 Jsonb(citations or []), Jsonb(when) if when is not None else None))

    def save_compress(self, room_id, summary, first_kept_seq):
        """first_kept_seq보다 앞의 대화를 LLM 문맥에서 빼고(기록은 남김) 요약을 바꾼다"""
        with self.pool.connection() as c, c.transaction():
            c.execute("UPDATE chat_messages SET in_context = FALSE WHERE room_id = %s AND seq < %s AND in_context",
                      (room_id, first_kept_seq))
            c.execute("UPDATE chat_rooms SET summary = %s WHERE id = %s", (summary, room_id))

    def create_room(self, room_id, user_id, title):
        """빈 채팅방을 만든다. 이미 있는 ID면 False"""
        with self.pool.connection() as c:
            return c.execute("INSERT INTO chat_rooms (id, user_id, title) VALUES (%s, %s, %s) ON CONFLICT (id) DO NOTHING",
                             (room_id, user_id, title)).rowcount > 0

    def room(self, room_id):
        """방 정보 (대화 제외). 없으면 None"""
        with self.pool.connection() as c:
            return c.execute("SELECT id, user_id, title, total_turns, created_at, updated_at FROM chat_rooms WHERE id = %s",
                             (room_id,)).fetchone()

    def rename(self, room_id, title):
        with self.pool.connection() as c:
            return c.execute("UPDATE chat_rooms SET title = %s WHERE id = %s", (title, room_id)).rowcount > 0

    def drop(self, room_id):
        with self.pool.connection() as c:
            return c.execute("DELETE FROM chat_rooms WHERE id = %s", (room_id,)).rowcount > 0

    def count(self):
        with self.pool.connection() as c:
            return c.execute("SELECT count(*) AS n FROM chat_rooms").fetchone()["n"]

    def list_rooms(self, user_id=None, limit=50):
        """채팅방 목록, 최근에 쓴 것부터. user_id를 주면 그 사용자 것만"""
        sql = "SELECT id, user_id, title, total_turns, created_at, updated_at FROM chat_rooms"
        args = []
        if user_id is not None:
            sql += " WHERE user_id = %s"
            args.append(user_id)
        sql += " ORDER BY updated_at DESC LIMIT %s"
        args.append(limit)
        with self.pool.connection() as c:
            return c.execute(sql, args).fetchall()

    def messages(self, room_id):
        """방의 대화 기록 전체 (압축된 것 포함), 오래된 것부터"""
        with self.pool.connection() as c:
            return c.execute(
                'SELECT seq, question, standalone, answer, citations, search_when AS "when", created_at'
                " FROM chat_messages WHERE room_id = %s ORDER BY seq", (room_id,)).fetchall()

