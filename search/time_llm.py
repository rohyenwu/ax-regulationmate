"""질문에서 시점을 추출한다 (방법 1의 1단계). LLM에 JSON 형식을 강제해서 부른다.

반환 예
  {"when": "현행"}
  {"when": "날짜", "start": "2021-01-01", "end": "2021-12-31"}
  {"when": "직전"} / {"when": "비교"} / {"when": "제정"} / {"when": "과거_모름"}

어느 LLM을 쓰나 (.env 또는 환경변수)
  KUMOH_AI_API_KEY와 KUMOH_AI_MODEL이 있으면 → 금오AI(BAZE API Gateway, OpenAI 방식)
      KUMOH_AI_BASE_URL  기본 https://api.baze.co/v1/gateway
      KUMOH_AI_MODEL     예 claude-haiku-5-5
  없으면 → 로컬 Ollama (SEARCH_LLM, 기본 qwen3.5:9b)

프롬프트는 2026-11-19 시험(experiments/route_test2.py)과 같다.
시험 결과 (20문항 + 상대 시점 12문항): qwen3.5:9b 20/20·9/12, 질문당 5~12초(CPU)
                                       금오AI claude-haiku-5-5 20/20·12/12, 질문당 약 2초 (2026-12-02)
임베딩은 이 파일과 상관없이 늘 Ollama를 쓴다 (post()는 search.py가 임베딩에 씀).
"""
import json
import os
import urllib.request
from pathlib import Path

try:
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parent.parent / ".env")  # 이미 있는 환경변수는 덮어쓰지 않음
except ImportError:
    pass

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434")
LLM = os.environ.get("SEARCH_LLM", "qwen3.5:9b")
# 모델을 메모리에 얼마나 올려 둘지. -1 = 계속 (Ollama 기본은 5분 뒤 내림 → 다음 질문이 느려짐)
KEEP_ALIVE = int(os.environ.get("OLLAMA_KEEP_ALIVE_SEC", "-1"))

KUMOH_URL = os.environ.get("KUMOH_AI_BASE_URL", "https://api.baze.co/v1/gateway").rstrip("/")
KUMOH_KEY = os.environ.get("KUMOH_AI_API_KEY", "")
KUMOH_MODEL = os.environ.get("KUMOH_AI_MODEL", "")
USE_KUMOH = bool(KUMOH_KEY and KUMOH_MODEL)

WHEN = ["현행", "날짜", "직전", "비교", "제정", "과거_모름"]
SCHEMA = {"type": "object", "properties": {
    "when": {"type": "string", "enum": WHEN},
    "start": {"type": "string"}, "end": {"type": "string"}}, "required": ["when"]}


def system_prompt(today):
    return (f"오늘은 {today}이다. 대학 규정 질문이 어느 시점의 규정을 묻는지 판단하라.\n"
            "- 현행: 지금 규정을 물음 (시점 표현이 없거나 '지금', '요즘', '현재', '바뀐 뒤' 등)\n"
            "- 날짜: 과거 시점을 날짜로 바꿀 수 있음. start~end에 YYYY-MM-DD로. 예 '2020년' → 2020-01-01~2020-12-31, "
            "'작년' → 작년 1년, '3년 전' → 그해 1년, '지난 학기' → 지난 학기 기간, '2021학번 입학할 때' → 2021-03-01~2021-03-31, "
            "'코로나 때' → 2020-01-01~2022-12-31. 개정된 때가 적힌 질문도 날짜. "
            "예 '2022년 3월에 개정되면서 뭐가 바뀌었어?' → 2022-03-01~2022-03-31\n"
            "- 직전: '개정 전', '바뀌기 전', '이전 규정'처럼 바로 앞 판의 내용만 물음\n"
            "- 비교: 최근 개정으로 무엇이 어떻게 바뀌었는지, 개정 전과 후(지금)가 어떻게 다른지 물음. "
            "예 '최근 개정으로 뭐가 달라졌어?', '개정 전후로 어떻게 바뀌었어?', '예전 규정이랑 지금이랑 달라?'\n"
            "- 제정: '처음 만들어졌을 때', '제정 당시'\n"
            "- 과거_모름: '예전에는', '옛날에는'처럼 과거지만 언제인지 모름\n"
            "JSON만 출력.")


def post(path, body, timeout=600):
    """Ollama 호출 (임베딩, 로컬 LLM)"""
    body = {"keep_alive": KEEP_ALIVE, **body}
    req = urllib.request.Request(OLLAMA_URL + path, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def ask_kumoh(messages, timeout=60):
    """금오AI (OpenAI Chat Completions 방식) → 답 글자"""
    # max_tokens는 넉넉히: 200이면 답(JSON)이 중간에 잘려 "현행"으로 잘못 처리되는 일이 있었다 (2026-12-22)
    body = {"model": KUMOH_MODEL, "messages": messages, "temperature": 0, "max_tokens": 2000,
            "response_format": {"type": "json_schema", "json_schema": {
                "name": "when", "schema": {**SCHEMA, "additionalProperties": False}}}}
    req = urllib.request.Request(KUMOH_URL + "/chat/completions/", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", "Authorization": "Bearer " + KUMOH_KEY})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())["choices"][0]["message"]["content"]


def ask_ollama(messages):
    out = post("/api/chat", {"model": LLM, "stream": False, "think": False, "format": SCHEMA,
                             "options": {"temperature": 0}, "messages": messages})
    return out["message"]["content"]


def llm_name():
    return f"금오AI {KUMOH_MODEL}" if USE_KUMOH else f"Ollama {LLM}"


def extract_time(question, today):
    """질문 → 시점 dict. 형식이 이상하면 현행으로 본다."""
    messages = [{"role": "system", "content": system_prompt(today)}, {"role": "user", "content": question}]
    try:
        r = json.loads(ask_kumoh(messages) if USE_KUMOH else ask_ollama(messages))
    except (KeyError, IndexError, TypeError, ValueError) as e:
        print(f"[시점 추출] LLM 답을 읽지 못해 현행으로 처리: {e!r}", flush=True)
        return {"when": "현행"}
    if not isinstance(r, dict) or r.get("when") not in WHEN:
        return {"when": "현행"}
    if r["when"] != "날짜":
        return {"when": r["when"]}
    return {"when": "날짜", "start": r.get("start") or "0000-01-01", "end": r.get("end") or "9999-12-31"}
