"""대화 기억의 크기 한도(컨텍스트 창)를 모델에 맞춰 정한다. 단위는 토큰.

대화 기억(요약 + 최근 대화)은 후속 질문을 고쳐 쓰는 LLM(MEMORY_MODEL, 없으면 ANSWER_MODEL)에 넘어간다.
그래서 한도는 그 모델의 컨텍스트 한도를 따른다.

정하는 순서
  1. CONTEXT_WINDOW_SIZE가 있으면 그 값 그대로 (모델과 상관없이 고정하고 싶을 때)
  2. 없으면 모델 한도 - 여유분(REWRITE_RESERVE) 과 상한(CONTEXT_WINDOW_CAP, 기본 32000) 중 작은 값.
     모델 한도는 게이트웨이의 GET /models 가 주는 context_limit (서버 프로세스마다 한 번 읽어 둔다).
     목록을 못 읽거나 모델이 목록에 없으면 FALLBACK_CONTEXT(128000)로 본다.
  상한을 두는 이유: 요즘 모델은 한도가 100만 토큰쯤이라 다 채우면 질문 하나에 입력 비용이 몇 달러, 시간이 수십 초가 된다.

토큰 수는 세지 않고 어림한다 (토크나이저가 모델마다 달라서). 한글·한자 1글자 = 1.5토큰, 나머지는 3글자 = 1토큰.
2026-12-21 답변 시스템 프롬프트(한국어 899자)로 잰 실제 값: gpt-6.2-sol 545, claude-haiku-5-5 941, 어림 985.
한국어 토큰이 많은 Claude 쪽에 맞춰 넉넉하게 잡았다 (GPT 계열에서는 한도보다 일찍 압축한다).

설정 (루트 .env)
  CONTEXT_WINDOW_SIZE  대화 기억 한도(토큰)를 직접 정한다. 비우면 모델에 맞춰 자동
  CONTEXT_WINDOW_CAP   자동일 때의 상한(토큰). 기본 32000
"""
import logging
import math
import os
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from answer import get_client, get_model, load_env  # noqa: E402

log = logging.getLogger("service")

FALLBACK_CONTEXT = 128_000  # 모델 한도를 모를 때
REWRITE_RESERVE = 4_000     # 고쳐 쓰기 호출에서 대화 말고 들어가는 것: 시스템 프롬프트, 새 질문, 출력
DEFAULT_CAP = 32_000
MIN_WINDOW = 2_000          # 아주 작은 모델이어도 이만큼은 쓴다

_limits = None
_limits_lock = threading.Lock()


def _env_int(name):
    load_env()
    value = os.environ.get(name, "").strip()
    try:
        return int(value) if value else None
    except ValueError:
        return None


def memory_model():
    """대화 기억을 받는 모델 (MEMORY_MODEL, 없으면 ANSWER_MODEL). 둘 다 없으면 None"""
    load_env()
    try:
        return os.environ.get("MEMORY_MODEL") or get_model()
    except RuntimeError:
        return None


def count_tokens(text):
    """토큰 수 어림: 한글·한자는 1글자 1.5토큰, 나머지는 3글자 1토큰"""
    if not text:
        return 0
    wide = sum(1 for ch in text if "\uac00" <= ch <= "\ud7a3" or "\u3130" <= ch <= "\u318f" or "\u4e00" <= ch <= "\u9fff")
    return math.ceil(wide * 1.5 + (len(text) - wide) / 3)


def truncate_tokens(text, max_tokens):
    """앞에서부터 max_tokens 안에 드는 만큼만 남긴다"""
    if count_tokens(text) <= max_tokens:
        return text
    lo, hi = 0, len(text)
    while lo < hi:  # count_tokens(text[:n])는 n이 커질수록 커지므로 이분 탐색
        mid = (lo + hi + 1) // 2
        if count_tokens(text[:mid]) <= max_tokens:
            lo = mid
        else:
            hi = mid - 1
    return text[:lo]


def _load_limits():
    """게이트웨이의 모델 목록 → {모델 ID: context_limit}. 실패하면 빈 dict"""
    try:
        models = get_client().models.list().data
    except Exception as e:  # 키 없음, 게이트웨이 장애, models 창구가 없는 서버
        log.warning("모델 목록을 읽지 못함 (%s): 대화 기억 한도는 %d 토큰 기준", type(e).__name__, FALLBACK_CONTEXT)
        return {}
    limits = {}
    for m in models:
        ctx = getattr(m, "context_limit", None) or (m.model_extra or {}).get("context_limit")
        if isinstance(ctx, int) and ctx > 0:
            limits[m.id] = ctx
    return limits


def model_context(model=None):
    """모델의 컨텍스트 한도(토큰)와 그 값의 출처 ("gateway" | "fallback")"""
    global _limits
    model = model or memory_model()
    with _limits_lock:
        if _limits is None:
            _limits = _load_limits()
        limits = _limits
    if model in limits:
        return limits[model], "gateway"
    return FALLBACK_CONTEXT, "fallback"


def window_info():
    """대화 기억 한도와 그렇게 정한 근거. /health와 로그에 쓴다"""
    fixed = _env_int("CONTEXT_WINDOW_SIZE")
    if fixed:
        return {"window": fixed, "source": "CONTEXT_WINDOW_SIZE", "model": memory_model()}
    model = memory_model()
    ctx, src = model_context(model)
    cap = _env_int("CONTEXT_WINDOW_CAP") or DEFAULT_CAP
    window = max(MIN_WINDOW, min(ctx - REWRITE_RESERVE, cap))
    return {"window": window, "source": "auto", "model": model, "model_context": ctx,
            "model_context_from": src, "cap": cap}


def window_tokens():
    return window_info()["window"]
