"""대화형 질의응답: 세션의 앞 대화를 기억해 후속 질문("그럼 대학원생은?")에도 답한다.

흐름
  1. 세션에 앞 대화가 있으면, 새 질문을 앞 대화 없이도 뜻이 통하는 질문으로 고쳐 쓴다 (LLM 1번).
     검색은 질문 글만 보고 찾기 때문에 "그럼 대학원생은?"을 그대로 넣으면 못 찾는다.
     첫 질문이면 이 단계를 건너뛴다.
  2. 고쳐 쓴 질문으로 answer()를 부른다 (검색 + 답변 LLM. service/answer.py는 그대로다).
  3. 질문·답변을 세션에 남기고, 대화 기억 한도(모델에 맞춤, service/context.py)를 넘었으면 오래된 대화를 요약한다 (LLM 1번, 넘을 때만).

앞 대화는 질문을 고쳐 쓰는 데만 쓴다. 답변 LLM은 고쳐 쓴 질문과 조문만 보므로, 답은 언제나 조문에서 나온다.
그래서 "방금 답을 한 줄로 줄여 줘"처럼 대화 자체를 묻는 말은 처리하지 못한다 (규정 질문으로 보고 검색한다).

설정 (루트 .env): MEMORY_MODEL  고쳐 쓰기·요약에 쓸 모델. 없으면 ANSWER_MODEL. 나머지는 service/memory.py 참고

확인 (프로젝트 루트에서. 한 세션으로 차례로 묻는다)
  python service/chat.py "2021년에 학교 유료주차장은 몇 시부터 몇 시까지 운영했어?" "그럼 지금은?"
"""
import logging
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import memory  # noqa: E402
from answer import NO_RESULT, REFUSED, answer, get_client, get_model, load_env  # noqa: E402

log = logging.getLogger("service")

REWRITE_SYSTEM = """\
당신은 국립금오공과대학교 규정집 질의응답 서비스의 질문 정리 담당이다.
사용자 메시지에는 지금까지의 대화(<대화> 태그)와 새 질문(<새질문> 태그)이 들어 있다.
새 질문을, 앞 대화를 모르는 사람이 읽어도 뜻이 통하는 질문 하나로 고쳐 써라. 고쳐 쓴 질문은 규정 검색에 쓰인다.

규칙
- "그럼", "그거", "거기", "그 규정", "위 경우"처럼 앞 대화를 가리키는 말은 실제 대상(규정 이름, 대상자, 조건)으로 바꾼다.
- 새 질문에 빠져 있지만 앞 대화에서 이어지는 대상·조건은 채워 넣는다.
- 시점: 새 질문에 시점이 있으면 그것을 쓴다. 없고 앞 질문의 시점("2021년", "개정 전")을 이어서 묻는 것이면 그 시점을 넣는다.
  "지금은?", "현재는?"처럼 현재를 물으면 앞의 과거 시점을 넣지 않는다.
- 새 질문이 앞 대화와 상관없는 새 주제이거나 이미 혼자서 뜻이 통하면 고치지 말고 그대로 낸다.
- 앞 대화의 답변 내용을 질문에 섞어 넣지 않는다. 질문에 답하지도 않는다.
- 사용자의 말투는 그대로 둔다. 고쳐 쓴 질문 한 줄만 출력한다. 따옴표, 설명, 머리말을 붙이지 않는다.
"""

SUMMARY_SYSTEM = """\
당신은 국립금오공과대학교 규정집 질의응답 서비스의 대화 기록 담당이다.
사용자 메시지에는 지금까지의 요약(<요약> 태그, 없을 수 있음)과 그 뒤에 이어진 대화(<대화> 태그)가 들어 있다.
둘을 합쳐 새 요약을 써라. 이 요약은 나중에 사용자의 후속 질문이 무엇을 가리키는지 알아내는 데만 쓰인다.

규칙
- 사용자가 무엇을 물었는지를 순서대로 남긴다: 규정 이름, 조 번호, 대상자(학부생·대학원생·교원·직원 등), 시점, 사용자가 밝힌 자기 조건.
- 답변은 질문마다 핵심 결론 한 줄만 남긴다. 조문을 옮겨 적지 않는다.
- 대화에 없는 내용을 보태지 않는다.
- 평문으로 {limit}자 이내. 요약 글만 출력한다.
"""


def memory_model():
    load_env()
    return os.environ.get("MEMORY_MODEL") or get_model()


def _ask_llm(system, user, client=None):
    response = (client or get_client()).chat.completions.create(
        model=memory_model(),
        messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
    )
    return (response.choices[0].message.content or "").strip()


def _turns_text(turns):
    return "\n".join(f"사용자: {t.question}\n도우미: {t.answer}" for t in turns)


def _history_text(session):
    parts = []
    if session.summary:
        parts.append(f"(앞부분 요약) {session.summary}")
    if session.turns:
        parts.append(_turns_text(session.turns))
    return "\n".join(parts)


def rewrite(question, session, client=None):
    """앞 대화를 반영해 혼자서도 뜻이 통하는 질문으로. 앞 대화가 없으면 그대로"""
    history = _history_text(session)
    if not history:
        return question
    text = _ask_llm(REWRITE_SYSTEM, f"<대화>\n{history}\n</대화>\n\n<새질문>{question}</새질문>", client)
    text = text.splitlines()[0].strip().strip('"“”') if text else ""
    # 빈 응답이거나 질문이 아니라 긴 글이 나왔으면(답을 해 버린 경우) 원래 질문을 쓴다
    if not text or len(text) > max(200, len(question) * 4):
        return question
    return text


SUMMARY_MAX = 4000  # 요약 글자 수 상한. 창이 커도 요약은 이 정도면 충분하다 (후속 질문이 가리키는 것만 찾으면 된다)


def summarize(summary, turns, client=None):
    limit = min(memory.window_size() // 4, SUMMARY_MAX)
    user = (f"<요약>\n{summary}\n</요약>\n\n" if summary else "") + f"<대화>\n{_turns_text(turns)}\n</대화>"
    return _ask_llm(SUMMARY_SYSTEM.format(limit=limit), user, client)


def chat(question, session_id=None, today=None, k=5, client=None, user_id=None):
    """질문 → answer()의 반환에 세 칸을 더한 것

    user_id        (선택) 웹사이트의 사용자 ID. 채팅방에 저장되고, 다른 사용자의 방이면 memory.AccessDenied

    반환에 더하는 칸
    session_id     이 대화의 세션 ID. 다음 질문에 그대로 넣어 보내면 대화가 이어진다
    question_used  검색·답변에 실제로 쓴 질문 (앞 대화를 반영해 고쳐 쓴 것. 첫 질문이면 원래 질문과 같다)
    turn           이 세션에 기억된 대화 수 (이번 것 포함. 못 찾았거나 답을 못 만든 질문은 세지 않는다)
    """
    session = memory.get_session(session_id, user_id)
    with session.lock:  # 같은 세션으로 요청이 겹쳐 오면 차례로 처리한다
        # 잠금을 기다리는 동안 앞 요청이 대화를 더했을 수 있으니 다시 읽는다 (DB 저장일 때. 메모리 저장은 같은 객체)
        session = memory.get_session(session.id, user_id)
        try:
            standalone = rewrite(question, session, client)
        except Exception:  # 고쳐 쓰기가 실패해도 원래 질문으로 답은 시도한다
            log.exception("질문 고쳐 쓰기 실패")
            standalone = question
        out = answer(standalone, today=today, k=k, client=client)
        # 못 찾았거나 답을 못 만든 질문은 남기지 않는다 (다음 질문을 고쳐 쓸 때 방해만 된다)
        if out["answer"] not in (NO_RESULT, REFUSED):
            memory.add_turn(session, question, standalone, out["answer"], out["citations"], out["when"])
            if memory.compress(session, lambda s, turns: summarize(s, turns, client)):
                log.info("세션 %s 압축: 요약 %d자, 원문 %d개", session.id, len(session.summary), len(session.turns))
        return {**out, "session_id": session.id, "question_used": standalone, "turn": session.total_turns}


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit('사용: python service/chat.py "첫 질문" "후속 질문" ...')
    sys.stdout.reconfigure(encoding="utf-8")
    sid = None
    for q in sys.argv[1:]:
        result = chat(q, session_id=sid)
        sid = result["session_id"]
        print(f"질문 {result['turn']}: {q}")
        if result["question_used"] != q:
            print(f"  → 검색에 쓴 질문: {result['question_used']}")
        print(result["answer"])
        print()
