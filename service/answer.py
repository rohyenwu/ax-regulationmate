"""질문 → 검색(retrieve) → 답변 LLM → {"answer", "citations", "when", "results"}.

답변 LLM: 금오공대 공용 생성형 AI 서비스의 API Gateway (OpenAI 호환, openai SDK의 Chat Completions).
루트 .env에 셋 다 필요
  OPENAI_BASE_URL  게이트웨이 주소 (https://api.baze.co/v1/gateway). 빼면 OpenAI 본서버로 간다
  OPENAI_API_KEY   API Gateway 화면의 'API 키' 탭에서 만든 키
  ANSWER_MODEL     쓸 모델 이름 (기본값 없음. '모델·요금' 탭의 모델 ID를 적는다)

확인 (프로젝트 루트에서, 검색은 가짜여도 답변 LLM은 실제로 호출한다)
  python service/answer.py "2021년에 학교 유료주차장은 몇 시부터 몇 시까지 운영했어?"
"""
import datetime
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from retriever import retrieve  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent

# 요청마다 바뀌는 것(오늘 날짜, 조문, 질문)은 여기 넣지 않는다 (앞부분이 같아야 프롬프트 캐시가 먹는다)
SYSTEM = """\
당신은 국립금오공과대학교 규정집 질의응답 도우미다. 교직원과 학생이 규정에 대해 묻는다.

사용자 메시지에는 검색으로 찾은 조문 목록(<조문> 태그, 번호 1부터)과 질문이 들어 있다.
검색은 질문이 묻는 시점에 시행 중이던 판에서 관련도 순으로 뽑은 것이라, 답과 상관없는 조문이 섞여 있다.
1번이 정답이라고 가정하지 말고 모든 조문을 읽은 뒤 질문에 실제로 답이 되는 조문만 근거로 써라.

답변 규칙
- 조문에 적힌 내용만으로 답한다. 조문에 없는 수치, 절차, 예외를 지어내지 않는다.
- 근거로 쓴 문장 끝에 조문 번호를 [1], [2]처럼 붙인다. 근거로 쓰지 않은 조문 번호는 붙이지 않는다.
- 첫 문장에서 질문에 바로 답하고, 필요하면 조건이나 예외를 덧붙인다. 조문 전체를 옮겨 적지 않는다.
- 어느 판 기준인지 밝힌다. 예: "2020-09-21 개정 교통관리규정 제5조에 따르면 …". 판 날짜는 개정일이므로 "시행"이라고 쓰지 않는다.
  질문이 과거 시점을 물었으면 그 시점의 규정임을 분명히 한다.
- 질문이 과거 시점을 물었으면, 근거로 쓴 조문의 "지금" 줄을 보고 마지막에 한 문장을 덧붙인다.
  "현행"이면 지금도 같은 내용이라고, "개정됨"이면 적힌 날짜에 바뀌어 현재는 다르다고,
  "현행 규정 아님"이면 이 규정은 현재 시행 중인 판이 없다고 알린다.
  바뀐 뒤의 내용은 조문 목록에 없으면 짐작해서 쓰지 않는다.
- 조문들로 답할 수 없으면 추측하지 말고, 찾은 조문으로는 확인되지 않는다고 말한다. 이때 조문 번호는 붙이지 않는다.
  관련은 있지만 질문에 딱 맞지는 않는 조문이 있으면 그 내용이 무엇인지 알려 주는 것은 좋다.
- 한국어 평문으로 쓴다. 마크다운 제목이나 표는 쓰지 않는다.
- 질문이 반말이어도 답은 항상 존댓말(합니다체)로 쓴다.
"""

WHEN_TEXT = {
    "현행": "현행 규정",
    "직전": "현행 바로 앞 판 (개정 전)",
    "비교": "현행 바로 앞 판(개정 전)과 현행 판(개정 후) 둘 다",
    "제정": "제정 당시의 첫 판",
    "과거_모름": "과거 (시점 불명, 현행이 아닌 판 전체)",
}
NO_RESULT = "관련 조문을 찾지 못했습니다. 질문을 조금 더 구체적으로 바꿔서 다시 물어봐 주세요."
REFUSED = "이 질문에는 답변을 생성하지 못했습니다."

_client = None


def load_env():
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")


def get_client():
    global _client
    if _client is None:
        from openai import OpenAI
        load_env()
        _client = OpenAI()  # OPENAI_API_KEY·OPENAI_BASE_URL을 환경에서 읽는다
    return _client


def get_model():
    load_env()
    model = os.environ.get("ANSWER_MODEL")
    if not model:
        raise RuntimeError("ANSWER_MODEL이 없음: 루트 .env에 쓸 모델 이름을 적을 것")
    return model


def when_text(when):
    if when.get("when") == "날짜":
        return f"{when['start']} ~ {when['end']} 사이에 시행 중이던 판"
    return WHEN_TEXT.get(when.get("when"), "현행 규정")


def article_name(num):
    """ "5" → 제5조, "13의2" → 제13조의2"""
    main, _, sub = str(num).partition("의")
    return f"제{main}조" + (f"의{sub}" if sub else "")


def now_text(r):
    """이 글이 지금도 시행 중인지 한 줄로. 검색 서버가 옛 양식이면(칸 없음) 빈 문자열"""
    if "is_current" not in r:
        return ""
    if r["is_current"]:
        return f'지금: 현행 ({r["from"]} 개정 판부터 지금까지 같은 내용)\n'
    if r["until"]:
        return f'지금: 개정됨 ({r["from"]} 개정 판부터 이 내용, {r["until"]} 개정에서 다른 내용으로 바뀜)\n'
    # 뒤에 판이 없는데 현행도 아님 = 규정에 현행 판이 없다 (폐지 등). 끝난 날짜는 검색 결과에 없다
    return f'지금: 현행 규정 아님 ({r["from"]} 개정 판부터 이 내용, 이 규정은 현재 시행 중인 판이 없음)\n'


def build_user_message(question, found, today):
    """조문 목록 + 질문. 조문을 앞에, 질문을 맨 뒤에 둔다."""
    parts = []
    for r in found["results"]:
        parts.append(
            f'<조문 번호="{r["rank"]}">\n'
            f'규정: {r["reg_name"]}\n'
            f'조: {article_name(r["num"])}({r["title"]})\n'
            f'이 글이 들어 있는 판(개정일): {", ".join(r["versions"])}\n'
            f'{now_text(r)}'
            f'본문:\n{r["text"]}\n'
            f'</조문>')
    return ("\n\n".join(parts)
            + f"\n\n오늘 날짜: {today}\n검색한 시점: {when_text(found['when'])}\n\n질문: {question}")


def cited(answer_text, results):
    """답변에 [n]으로 붙은 조문만, 처음 나온 순서대로"""
    by_rank = {r["rank"]: r for r in results}
    out, seen = [], set()
    for n in re.findall(r"\[(\d+)\]", answer_text):
        n = int(n)
        if n in by_rank and n not in seen:
            seen.add(n)
            r = by_rank[n]
            out.append({"n": n, "reg_id": r["reg_id"], "reg_name": r["reg_name"], "num": r["num"],
                        "title": r["title"], "versions": r["versions"], "article_id": r["article_id"],
                        "from": r.get("from"), "until": r.get("until"), "is_current": r.get("is_current")})
    return out


def answer(question, today=None, k=5, client=None):
    """질문 → {"answer": 답변, "citations": [근거 조문], "when": 시점, "results": 검색 결과 전체}

    citations의 n은 답변 안의 [n]과 같다. results는 화면에서 원문을 펼쳐 보여줄 때 쓴다.
    """
    today = today or datetime.date.today().isoformat()
    found = retrieve(question, today=today, k=k)
    base = {"when": found["when"], "results": found["results"]}
    if not found["results"]:
        return {"answer": NO_RESULT, "citations": [], **base}

    # temperature·최대 토큰은 모델마다 받는 이름·범위가 달라서 넣지 않는다 (모델 기본값 사용)
    response = (client or get_client()).chat.completions.create(
        model=get_model(),
        messages=[{"role": "system", "content": SYSTEM},
                  {"role": "user", "content": build_user_message(question, found, today)}],
    )
    message = response.choices[0].message
    text = (message.content or "").strip()
    if getattr(message, "refusal", None) or not text:  # 모델이 답을 거절했거나 빈 응답
        return {"answer": REFUSED, "citations": [], **base}
    return {"answer": text, "citations": cited(text, found["results"]), **base}


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit('사용: python service/answer.py "질문" [오늘날짜 YYYY-MM-DD]')
    sys.stdout.reconfigure(encoding="utf-8")
    out = answer(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else None)
    print(out["answer"])
    print()
    print(json.dumps(out["citations"], ensure_ascii=False, indent=2))
