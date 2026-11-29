"""질문에서 시점을 추출한다 (방법 1의 1단계). LLM: Ollama qwen3.5:9b, JSON 형식 강제.

반환 예
  {"when": "현행"}
  {"when": "날짜", "start": "2021-01-01", "end": "2021-12-31"}
  {"when": "직전"} / {"when": "제정"} / {"when": "과거_모름"}

프롬프트는 2026-11-19 시험(experiments/route_test2.py, 20문항 시점 판단 20/20)과 같다.
"""
import json
import os
import urllib.request

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434")
LLM = os.environ.get("SEARCH_LLM", "qwen3.5:9b")
# 모델을 메모리에 얼마나 올려 둘지. -1 = 계속 (Ollama 기본은 5분 뒤 내림 → 다음 질문이 느려짐)
KEEP_ALIVE = int(os.environ.get("OLLAMA_KEEP_ALIVE_SEC", "-1"))

WHEN = ["현행", "날짜", "직전", "제정", "과거_모름"]
SCHEMA = {"type": "object", "properties": {
    "when": {"type": "string", "enum": WHEN},
    "start": {"type": "string"}, "end": {"type": "string"}}, "required": ["when"]}


def system_prompt(today):
    return (f"오늘은 {today}이다. 대학 규정 질문이 어느 시점의 규정을 묻는지 판단하라.\n"
            "- 현행: 지금 규정을 물음 (시점 표현이 없거나 '지금', '요즘', '현재', '바뀐 뒤' 등)\n"
            "- 날짜: 과거 시점을 날짜로 바꿀 수 있음. start~end에 YYYY-MM-DD로. 예 '2020년' → 2020-01-01~2020-12-31, "
            "'작년' → 작년 1년, '3년 전' → 그해 1년, '지난 학기' → 지난 학기 기간, '2021학번 입학할 때' → 2021-03-01~2021-03-31, "
            "'코로나 때' → 2020-01-01~2022-12-31\n"
            "- 직전: '개정 전', '바뀌기 전', '이전 규정'처럼 바로 앞 판\n"
            "- 제정: '처음 만들어졌을 때', '제정 당시'\n"
            "- 과거_모름: '예전에는', '옛날에는'처럼 과거지만 언제인지 모름\n"
            "JSON만 출력.")


def post(path, body, timeout=600):
    body = {"keep_alive": KEEP_ALIVE, **body}
    req = urllib.request.Request(OLLAMA_URL + path, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def extract_time(question, today):
    """질문 → 시점 dict. 형식이 이상하면 현행으로 본다."""
    out = post("/api/chat", {"model": LLM, "stream": False, "think": False, "format": SCHEMA,
                             "options": {"temperature": 0},
                             "messages": [{"role": "system", "content": system_prompt(today)},
                                          {"role": "user", "content": question}]})
    try:
        r = json.loads(out["message"]["content"])
    except (KeyError, ValueError):
        return {"when": "현행"}
    if r.get("when") not in WHEN:
        return {"when": "현행"}
    if r["when"] != "날짜":
        return {"when": r["when"]}
    return {"when": "날짜", "start": r.get("start") or "0000-01-01", "end": r.get("end") or "9999-12-31"}
