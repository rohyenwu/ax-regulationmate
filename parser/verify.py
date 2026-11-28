"""split.py 결과 자동 검증.

사용: python parser/verify.py <추출 디렉터리> <파싱 디렉터리>
검사:
 1. 버려진 문장: 원문 본문·부칙의 줄이 잘린 결과 어딘가에 남아 있는지
 2. 조문 내부 인용: 본문의 "제N조제M항제K호" 인용이 실제로 있는 조·항·호를 가리키는지
 3. 이력과 부칙 짝: 맨 위 제·개정 이력의 규정 번호마다 같은 번호의 부칙이 있는지
 4. 버전 간 비교: 같은 규정의 바로 앞 버전과 조 개수·조 제목이 크게 다른지
결과: <파싱>/verify_report.csv (문서별), 화면에 요약
"""
import collections
import csv
import json
import re
import sys
from pathlib import Path

LEAD = re.compile(
    r"^\s*(제\s*\d+\s*조\s*(?:의\s*\d+|\d+)?\s*[\(（【\[][^)）】\]]*[\)）】\]]|제\s*\d+\s*(?:장|절|관)"
    r"|[①-⑳㉑-㉟➀-➉⓵-⓾]\s*(?:[\(（][^)）]{1,30}[\)）])?|\(\d+\)|\d+\s*[.．]|[가-하]\s*[.．]|\d+\))\s*")
NORM = re.compile(r"[\s　·․・ㆍ]+")
# 같은 규정 안의 인용: 바로 앞에 「…」나 법령명이 붙지 않은 "제N조…"
REF = re.compile(r"제\s*(\d+)\s*조(?:\s*의\s*(\d+))?(?:\s*제\s*(\d+)\s*항)?(?:\s*제\s*(\d+)\s*호)?")
EXTERNAL_BEFORE = re.compile(r"(」|｣|』|법|령|규칙|규정|학칙|세칙|지침|조례|정관|이라\s*한다\))\s*$")
# 「○○법」 제3조 및 제5조 / 학칙 제88조 내지 제92조 처럼 앞의 법령 인용에 이어지는 경우
EXTERNAL_CHAIN = re.compile(
    r"(」|｣|』|법|령|규칙|규정|학칙|세칙|지침|이라\s*한다\))\s*(제\s*\d+\s*조[^.。]{0,30}?)(및|또는|내지|부터|,|·|ㆍ|와|과)\s*$")


def norm(s):
    return NORM.sub("", s)


def walk(units):
    for u in units:
        yield u
        yield from walk(u["children"])


def text_pool(doc):
    parts = [doc["title"]] + [h["raw"] for h in doc["history"]] + doc["agenda"] + doc.get("head_other", [])
    for u in walk(doc["body"]):
        parts += [u.get("title") or "", u["text"]] + [n for n in u["notes"] if isinstance(n, str)]
    for a in doc["addenda"]:
        parts.append(a["header"])
        for u in walk(a["units"]):
            parts += [u.get("title") or "", u["text"]] + [n for n in u["notes"] if isinstance(n, str)]
    for a in doc["appendices"]:
        parts += [a["header"]] + a["lines"]
    return norm(" ".join(parts))


def check_dropped(raw_lines, doc):
    pool = text_pool(doc)
    dropped = []
    for line in raw_lines:
        s = line
        while True:  # "제3조(…) ① 1. …"처럼 앞 기호가 여러 개 붙은 경우 모두 뗀다
            t = LEAD.sub("", s, count=1)
            if t == s:
                break
            s = t
        body = norm(s)
        if len(body) < 4:
            continue
        if body not in pool and body[:20] not in pool:
            dropped.append(line.strip()[:70])
    return dropped


def index_body(doc):
    """조 번호 → {항 번호 → set(호 번호)}, 항 없는 조의 호는 항 0에."""
    idx = {}
    for u in walk(doc["body"]):
        if u["unit"] != "조":
            continue
        hangs = {0: set()}
        for c in u["children"]:
            if c["unit"] == "항":
                hangs[c["num"]] = {h["num"] for h in c["children"] if h["unit"] == "호"}
            elif c["unit"] == "호":
                hangs[0].add(c["num"])
        idx[str(u["num"])] = (hangs, bool(u["text"]))
    return idx


def check_refs(doc):
    idx = index_body(doc)
    ok, bad = 0, []
    for u in walk(doc["body"]):
        for t in [u["text"]] + [n for n in u["notes"] if isinstance(n, str)]:
            for m in REF.finditer(t):
                before = t[max(0, m.start() - 12):m.start()]
                if EXTERNAL_BEFORE.search(before) or "같은" in before[-4:] \
                        or EXTERNAL_CHAIN.search(t[max(0, m.start() - 60):m.start()]):
                    continue
                jo = m.group(1) + (f"의{m.group(2)}" if m.group(2) else "")
                hang = int(m.group(3)) if m.group(3) else None
                ho = int(m.group(4)) if m.group(4) else None
                if jo not in idx:
                    bad.append(("조 없음", m.group(0), t[:60]))
                    continue
                hangs, has_text = idx[jo]
                if hang is not None and hang not in hangs:
                    if not (hang == 1 and len(hangs) == 1):  # 항 나뉘지 않은 조의 제1항
                        bad.append(("항 없음", m.group(0), t[:60]))
                        continue
                if ho is not None:
                    pool = hangs.get(hang if hang is not None else 0, set()) | (hangs[0] if hang == 1 and len(hangs) == 1 else set())
                    if hang is None:
                        # "제5조제4호"처럼 항을 빼고 줄여 쓴 인용: 어느 항에든 그 호가 있으면 인정
                        pool = set().union(*hangs.values())
                    if ho not in pool:
                        bad.append(("호 없음", m.group(0), t[:60]))
                        continue
                ok += 1
    return ok, bad


def check_addenda(doc):
    hist = {h["reg_no"] for h in doc["history"] if h["reg_no"]}
    ad = {a["reg_no"] for a in doc["addenda"] if a["reg_no"]}
    if not hist or not ad:
        return None, []
    missing = sorted(hist - ad)
    return len(hist & ad) / len(hist), missing


def jo_titles(doc):
    return [(u["num"], u.get("title", "")) for u in walk(doc["body"]) if u["unit"] == "조"]


def main(extracted, parsed):
    extracted, parsed = Path(extracted), Path(parsed)
    summary = list(csv.DictReader(open(parsed / "summary.csv", encoding="utf-8-sig")))
    rows, ref_bad_all = [], collections.Counter()
    ref_examples = collections.defaultdict(list)
    tot_ok = tot_bad = 0
    by_art = collections.defaultdict(list)
    for r in summary:
        doc = json.loads((parsed / (r["file"] + ".json")).read_text(encoding="utf-8"))
        blocks = json.loads((extracted / "blocks" / (r["file"] + ".json")).read_text(encoding="utf-8"))
        raw = [t for b in blocks if b["type"] == "p" for t in b["text"].split("\n") if t.strip()]
        dropped = check_dropped(raw, doc)
        ok, bad = check_refs(doc)
        tot_ok += ok
        tot_bad += len(bad)
        for kind, ref, ctx in bad:
            ref_bad_all[kind] += 1
            if len(ref_examples[kind]) < 6:
                ref_examples[kind].append(f"{r['article_no']} {r['date']} | {ref} | {ctx}")
        match, missing = check_addenda(doc)
        by_art[r["article_no"]].append((r["date"], r["file"], jo_titles(doc)))
        rows.append({"file": r["file"], "article_no": r["article_no"], "date": r["date"],
                     "dropped_lines": len(dropped), "dropped_example": dropped[0] if dropped else "",
                     "refs_ok": ok, "refs_bad": len(bad), "bad_example": f"{bad[0][1]} | {bad[0][2]}" if bad else "",
                     "addenda_match": "" if match is None else f"{match:.2f}",
                     "addenda_missing": ";".join(map(str, missing[:5])), "version_flag": ""})

    # 4) 버전 간 비교
    flags = 0
    pos = {r["file"]: r for r in rows}
    for art, vs in by_art.items():
        vs.sort()
        for (d0, f0, t0), (d1, f1, t1) in zip(vs, vs[1:]):
            n0, n1 = len(t0), len(t1)
            s0, s1 = {x[1] for x in t0}, {x[1] for x in t1}
            jac = len(s0 & s1) / max(1, len(s0 | s1))
            if n0 and n1 and (abs(n1 - n0) / max(n0, n1) > 0.3 and jac < 0.5):
                pos[f1]["version_flag"] = f"이전 버전 조 {n0}개 → {n1}개, 제목 일치 {jac:.0%}"
                flags += 1

    with open(parsed / "verify_report.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)

    n = len(rows)
    print(f"[1] 버려진 문장: 있는 문서 {sum(r['dropped_lines'] > 0 for r in rows)}/{n}, 줄 {sum(r['dropped_lines'] for r in rows)}개")
    for r in [r for r in rows if r["dropped_lines"]][:6]:
        print(f"     {r['article_no']} {r['date']} | {r['dropped_example']}")
    print(f"[2] 조문 내부 인용: {tot_ok + tot_bad}개 중 맞음 {tot_ok} ({tot_ok / max(1, tot_ok + tot_bad):.1%}), 안 맞음 {tot_bad}")
    for k, v in ref_bad_all.most_common():
        print(f"     {k}: {v}")
        for e in ref_examples[k][:4]:
            print(f"        {e}")
    m = [float(r["addenda_match"]) for r in rows if r["addenda_match"]]
    print(f"[3] 이력-부칙 짝: 비교 가능 문서 {len(m)}, 전부 짝 맞음 {sum(x == 1 for x in m)}, 평균 일치율 {sum(m) / max(1, len(m)):.1%}")
    for r in [r for r in rows if r["addenda_missing"]][:5]:
        print(f"     {r['article_no']} {r['date']} | 부칙 없는 이력 번호: {r['addenda_missing']}")
    print(f"[4] 버전 간 급변: {flags}건")
    for r in [r for r in rows if r["version_flag"]][:6]:
        print(f"     {r['article_no']} {r['date']} | {r['version_flag']}")


if __name__ == "__main__":
    main(*sys.argv[1:3])
