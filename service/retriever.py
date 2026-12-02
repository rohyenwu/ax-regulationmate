"""검색 창구: 질문 → {"when": 시점, "results": [조문 Top-k]}.

서비스(답변 생성, API, MCP)는 검색 서버를 직접 부르지 않고 여기 retrieve()만 부른다.
반환 모양은 search/README.md "4. 출력"과 같다.

가짜/진짜 전환 (환경변수 USE_FAKE_SEARCH, 루트 .env에 적어도 됨)
  1 (기본) : 가짜 결과. 검색 서버 없이 돈다.
  0        : 검색 서버(docker compose up -d 로 띄운 search 컨테이너)에 POST /search.
             주소는 SEARCH_URL (기본 http://localhost:8000). CPU에서는 질문당 10~20초 걸린다.

확인 (프로젝트 루트에서)
  python service/retriever.py "2021년에 학교 유료주차장은 몇 시부터 몇 시까지 운영했어?"
"""
import json
import os
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TIMEOUT = 180  # 초. 검색 서버의 LLM 시점 추출이 느릴 수 있다


def _env(name, default):
    try:
        from dotenv import load_dotenv
        load_dotenv(ROOT / ".env")
    except ImportError:
        pass
    return os.environ.get(name, default)


def use_fake():
    return _env("USE_FAKE_SEARCH", "1") != "0"


def search_url():
    return _env("SEARCH_URL", "http://localhost:8000").rstrip("/")


def retrieve(question, today=None, k=5):
    """질문 → {"when": {...}, "results": [{rank, score, reg_id, reg_name, num, title, text, versions, article_id,
    from, until, is_current}]}  (from~until = 그 글의 전체 시행 기간. 현행 여부는 is_current로 본다)"""
    if use_fake():
        return _fake(question, k)
    body = {"question": question, "k": k}
    if today:
        body["today"] = today
    req = urllib.request.Request(search_url() + "/search", data=json.dumps(body).encode("utf-8"),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:  # 서버가 꺼져 있으면 urllib.error.URLError
        return json.loads(r.read())


def search_ready():
    """검색 서버가 응답하는지 (가짜 모드면 항상 True)"""
    if use_fake():
        return True
    try:
        with urllib.request.urlopen(search_url() + "/health", timeout=3) as r:
            return r.status == 200
    except OSError:
        return False


# ---------------------------------------------------------------- 가짜 결과
# 1번만 search/README.md 예시(실제 조문)이고 2·3번은 시험용으로 지어낸 글이다. 답변에 그대로 쓰면 안 된다.
# 질문과 상관없이 같은 결과가 나온다. 질문에 "못찾는"이 들어 있으면 빈 결과(근거 없음 처리 시험용).
_FAKE_WHEN = {"when": "날짜", "start": "2021-01-01", "end": "2021-12-31"}
_FAKE_RESULTS = [
    {"rank": 1, "score": 0.771, "reg_id": "53", "reg_name": "국립금오공과대학교 교통관리규정",
     "num": "5", "title": "주차장 운영시간",
     "text": "유료주차장은 08시부터 20시까지(토요일,공휴일 제외)운영을 원칙으로 한다.",
     "versions": ["2020-09-21"], "article_id": "53@2020-09-21/조5",
     "from": "2020-09-21", "until": None, "is_current": True},
    {"rank": 2, "score": 0.642, "reg_id": "53", "reg_name": "국립금오공과대학교 교통관리규정",
     "num": "6", "title": "주차요금",
     "text": "[가짜] 주차요금은 별표 1과 같다.\n① 정기주차권은 학기 단위로 발급한다.",
     "versions": ["2019-03-01", "2020-09-21"], "article_id": "53@2020-09-21/조6",
     "from": "2019-03-01", "until": "2023-03-01", "is_current": False},
    {"rank": 3, "score": 0.588, "reg_id": "210", "reg_name": "국립금오공과대학교 학칙",
     "num": "13의2", "title": "시설의 이용",
     "text": "[가짜] 학교 시설의 이용에 필요한 사항은 총장이 따로 정한다.",
     "versions": ["2020-08-27"], "article_id": "210@2020-08-27/조13의2",
     "from": "2020-08-27", "until": None, "is_current": True},
]


def _fake(question, k):
    if "못찾는" in question:
        return {"when": {"when": "현행"}, "results": []}
    return {"when": dict(_FAKE_WHEN), "results": [dict(r) for r in _FAKE_RESULTS[:k]]}


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit('사용: python service/retriever.py "질문" [오늘날짜 YYYY-MM-DD]')
    sys.stdout.reconfigure(encoding="utf-8")
    out = retrieve(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else None)
    print(json.dumps(out, ensure_ascii=False, indent=2))
