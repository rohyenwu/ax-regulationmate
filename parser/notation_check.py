"""전문(규정 원문)의 조·항·호·목 표기 형식 전수 검사.

사용: python parser/notation_check.py data/extracted
각 문단의 맨 앞 표기를 넓은 패턴으로 잡아 '표준 형식'과 '변형'으로 분류하고,
변형별 건수·문서 수·예시를 출력한다. 본문 표 안의 문단과 별표/별지 이후는 제외한다.
"""
import collections
import json
import re
import sys
from pathlib import Path

import pandas as pd

# (레벨, 형식 이름, 패턴) - 위에서부터 먼저 맞는 것으로 분류
PATTERNS = [
    # 조
    ("조", "표준 제N조(제목)", r"제\d+조(의\d+)?\("),
    ("조", "제N조 (제목) - 괄호 앞 공백", r"제\d+조(의\d+)?\s+\("),
    ("조", "제 N 조 - 숫자 주위 공백", r"제\s+\d+\s*조|제\d+\s+조"),
    ("조", "제N조의 N - 가지번호 공백", r"제\d+조의\s+\d+"),
    ("조", "제N조N(제목) - '의' 누락", r"제\d+조\d+\s*\("),
    ("조", "제N조【제목】/[제목]/<제목> - 다른 괄호", r"제\d+조(의\d+)?\s*[【\[<〔（]"),
    ("조", "제N조 삭제", r"제\d+조(의\d+)?\s*삭제"),
    ("개정지시문", "제N조 중/제N조제N항을 ... 한다", r"제\d+조(의\d+)?(\s*제\d+(항|호|조))*\s*(중|을|를|의|부터|및|,|·|제목)"),
    ("조", "제N조 (제목 없음)", r"제\d+조(의\d+)?(?![\d의])"),
    ("조", "N조 - '제' 없음", r"\d+조(의\d+)?\s*[\(（]"),
    ("조", "제N장/절 오인 방지", r"$^"),
    # 항
    ("항", "표준 ①②③", r"[①-⑳]"),
    ("항", "㉑ 이상 원문자", r"[㉑-㊿]"),
    ("항", "(1) 괄호숫자", r"\(\d+\)"),
    ("항", "⑴ 괄호숫자 특수문자", r"[⑴-⒇]"),
    # 호
    ("호", "표준 1.", r"\d+\.\s"),
    ("호", "1.(공백 없음)", r"\d+\.(?=[가-힣A-Za-z「“\"(])"),
    ("세목", "1) 반괄호 (목 아래)", r"\d+\)"),
    ("호", "N의N. 가지호", r"\d+의\d+\."),
    # 목
    ("목", "표준 가.", r"[가-하]\.\s"),
    ("목", "가.(공백 없음)", r"[가-하]\.(?=\S)"),
    ("목", "가) 반괄호", r"[가-하]\)"),
    ("목", "(가) 괄호", r"\([가-하]\)"),
    ("목", "㉮ 원문자 한글", r"[㉮-㉻]"),
    # 그 밖의 글머리
    ("기타", "1) 하위/2) ...", r"\d+\)"),
    ("기타", "○/●/- 글머리", r"[○●◦·\-※□■▪]"),
]
COMPILED = [(lvl, name, re.compile(r"\s*(?:" + p + ")")) for lvl, name, p in PATTERNS]
RE_JANG = re.compile(r"\s*제\s*\d+\s*(장|절|관)\s")
RE_BUCHIK = re.compile(r"\s*부\s*칙")
RE_BYEOL = re.compile(r"\s*[\[［<〔【]?\s*별\s*(표|지)")
RE_HANG_NUM = "①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳"


def classify(text):
    for lvl, name, rx in COMPILED:
        if rx.match(text):
            return lvl, name
    return None, None


def top_paras(blocks):
    """본문 흐름의 문단만 (표 안 제외)."""
    for b in blocks:
        if b["type"] == "p":
            yield from b["text"].split("\n")  # 문단 내 강제 줄바꿈도 별도 줄로


def check_doc(blocks):
    """문서 하나를 훑어 (레벨, 형식, 텍스트, 구역)과 순서 이상을 돌려준다."""
    items, order_issues = [], []
    zone = "본문"
    jo_no = 0
    last_hang = 0
    last_ho = 0
    parent = None  # 직전 상위 레벨
    for raw in top_paras(blocks):
        t = raw.strip()
        if not t:
            continue
        if RE_BUCHIK.match(t) and len(t) < 60:
            zone = "부칙"
        elif RE_BYEOL.match(t) and len(t) < 60:
            zone = "별표/별지"
        if zone == "별표/별지":
            continue
        if RE_JANG.match(t):
            continue
        lvl, name = classify(raw)
        if not lvl:
            continue
        items.append((lvl, name, t[:80], zone))
        if lvl == "개정지시문":
            continue
        if lvl == "조":
            m = re.search(r"\d+", t)
            jo_no = int(m.group()) if m else jo_no
            last_hang = last_ho = 0
            parent = "조"
            # 조 제목 뒤에 1항이 같은 줄로 이어지는 경우
            rest = re.sub(r"^\s*제\s*\d+\s*조(의\s*\d+)?\s*[\(（][^)）]*[\)）]\s*", "", raw)
            if rest[:1] and rest[0] in RE_HANG_NUM:
                last_hang = RE_HANG_NUM.index(rest[0]) + 1
                parent = "항"
                items.append(("항", "표준 ①②③ (조 제목 줄에 붙음)", t[:80], zone))
        elif zone == "부칙":
            continue  # 부칙은 다른 규정 개정문이 섞여 있어 번호 순서 검사 제외
        elif lvl == "항" and name.startswith("표준"):
            n = RE_HANG_NUM.index(t[0]) + 1
            if n != last_hang + 1:
                order_issues.append(("항 번호 건너뜀/역행", f"제{jo_no}조: {last_hang}→{n}", t[:60], zone))
            last_hang, last_ho, parent = n, 0, "항"
        elif lvl == "호" and not name.startswith("N의N"):
            n = int(re.match(r"\s*(\d+)", t).group(1))
            if n != last_ho + 1:
                order_issues.append(("호 번호 건너뜀/역행", f"제{jo_no}조 {last_hang}항: {last_ho}→{n}", t[:60], zone))
            if parent is None:
                order_issues.append(("조 없이 호", f"제{jo_no}조", t[:60], zone))
            last_ho = n
    return items, order_issues


def main(extracted):
    extracted = Path(extracted)
    survey = pd.read_csv(extracted / "survey.csv")
    docs = survey[(survey.kind == "전문") & (survey.status == "ok")]
    fmt = collections.defaultdict(lambda: {"count": 0, "docs": set(), "zones": collections.Counter(), "ex": []})
    issues = collections.defaultdict(lambda: {"count": 0, "docs": set(), "ex": []})
    agenda_docs = []
    for f in docs.file:
        stem = Path(f).stem
        blocks = json.loads((extracted / "blocks" / (stem + ".json")).read_text(encoding="utf-8"))
        first = [b["text"].strip() for b in blocks if b["type"] == "p" and b["text"].strip()][:40]
        if any(re.match(r"1\.\s*(개정|제정|폐지)\s*(사유|이유)", t) for t in first):
            agenda_docs.append(stem)
            continue
        items, order = check_doc(blocks)
        for lvl, name, text, zone in items:
            e = fmt[(lvl, name)]
            e["count"] += 1
            e["docs"].add(stem)
            e["zones"][zone] += 1
            ex = f"[{stem.split('_')[0]}] {text}"
            if len(e["ex"]) < 4 and ex not in e["ex"]:
                e["ex"].append(ex)
        for kind, where, text, zone in order:
            e = issues[(kind, zone)]
            e["count"] += 1
            e["docs"].add(stem)
            ex = f"[{stem.split('_')[0]}] {where} | {text}"
            if len(e["ex"]) < 6 and ex not in e["ex"]:
                e["ex"].append(ex)

    print(f"검사 문서: 전문 {len(docs)}건 (개정 안건 문서가 전문으로 올라온 {len(agenda_docs)}건 제외)")
    print("  해당 규정:", sorted({d.split("_")[0] for d in agenda_docs}), "\n")
    print("== 표기 형식별 집계 ==")
    for (lvl, name), e in sorted(fmt.items(), key=lambda kv: (["조", "항", "호", "목", "세목", "개정지시문", "기타"].index(kv[0][0]), -kv[1]["count"])):
        print(f"[{lvl}] {name}: {e['count']}회 / {len(e['docs'])}개 문서  구역={dict(e['zones'])}")
        if not name.startswith("표준"):
            for x in e["ex"]:
                print("      예)", x)
    print("\n== 번호 순서 이상 ==")
    for (kind, zone), e in sorted(issues.items(), key=lambda kv: -kv[1]["count"]):
        print(f"{kind} ({zone}): {e['count']}회 / {len(e['docs'])}개 문서")
        for x in e["ex"]:
            print("      예)", x)


if __name__ == "__main__":
    main(sys.argv[1])
