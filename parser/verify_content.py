"""기호로 자른 조·항·호·목이 문장 내용으로 봐도 맞는지 교차 확인.

사용: python parser/verify_content.py <파싱 디렉터리>
 - 호: 호가 달린 상위 문장(항 또는 조)이 "다음 각 호", "다음과 같다" 같은 나열 예고로 끝나는지
 - 목: 목이 달린 호 문장이 나열 예고를 하는지
 - 조: 조 제목이 짧은 이름 형태인지(문장이 아닌지)
 - 항: 항 문장이 다른 단위 기호로 시작하지 않는지
"""
import collections
import json
import re
import sys
from pathlib import Path

# 하위 항목 나열을 예고하는 표현
INTRO = re.compile(
    r"다음\s*각\s*(호|목)|다음\s*(과|와)\s*같|아래\s*(와|과)\s*같|다음\s*(의|에|중|사항|경우|요건|기준|업무|서류|각|어느)"
    r"|다음\s*\S{1,10}(을|를|이|가|은|는|으로|로)|각\s*호|분장한다|분장\s*사항|해당하는|구분한다|구분하며|다음과\s*같이|[:：]\s*$|같다\.?\s*$")
# 소제목형 상위 문장(예: "1. 일반대학원" 아래 "가. 석사과정"): 짧고 문장으로 끝나지 않음
HEADING = re.compile(r"^[^.。]{1,40}$")
SENTENCE_END = re.compile(r"(다|함|음)\.\s*$")
OTHER_MARK = re.compile(r"^\s*(\d+\s*[.．]\s|[가-하]\s*[.．]\s|제\s*\d+\s*조\s*\()")


def walk(units, parent=None):
    for u in units:
        yield u, parent
        yield from walk(u["children"], u)


def main(parsed):
    parsed = Path(parsed)
    stat = collections.Counter()
    bad = collections.defaultdict(list)
    for f in sorted(parsed.glob("*.json")):
        doc = json.loads(f.read_text(encoding="utf-8"))
        art = f.name.split("_")[0]
        seen = set()
        for u, p in walk(doc["body"]):
            if u["unit"] == "조":
                stat["조"] += 1
                title = u.get("title") or ""
                if len(title) > 30 or SENTENCE_END.search(title):
                    bad["조 제목이 문장 같음"].append(f"{art} 제{u['num']}조({title[:40]})")
                else:
                    stat["조 ok"] += 1
            elif u["unit"] == "항":
                stat["항"] += 1
                if OTHER_MARK.match(u["text"]):
                    bad["항 문장이 다른 기호로 시작"].append(f"{art} {u['num']}항: {u['text'][:50]}")
                else:
                    stat["항 ok"] += 1
            elif u["unit"] in ("호", "목") and id(p) not in seen:
                # 같은 부모 아래 호(목) 묶음 단위로 한 번만 센다
                seen.add(id(p))
                key = u["unit"]
                stat[key + " 묶음"] += 1
                intro = (p.get("title") or "") + " " + p["text"] if p["unit"] == "조" else p["text"]
                heading = p["unit"] == "호" and HEADING.match(p["text"].strip()) and not SENTENCE_END.search(p["text"])
                if INTRO.search(intro) or not p["text"].strip() or heading:
                    stat[key + " 묶음 ok"] += 1
                else:
                    first = next(c for c in p["children"] if c["unit"] == key)
                    bad[f"{key} 위 문장이 나열 예고 없음"].append(
                        f"{art} [{p['unit']} {p['num']}] {p['text'][-45:]}  →  {first['num']}. {first['text'][:30]}")
    for k in ("조", "항", "호 묶음", "목 묶음"):
        ok = stat[k + " ok"]
        print(f"{k}: {stat[k]}개 중 내용상 맞음 {ok} ({ok / max(1, stat[k]):.1%})")
    for k, v in bad.items():
        print(f"\n## {k}: {len(v)}")
        for e in v[:10]:
            print("   ", e)


if __name__ == "__main__":
    main(sys.argv[1])
