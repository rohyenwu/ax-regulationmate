"""1단계 추출(hwp_extract) 결과를 한글 프로그램이 저장한 정답(HTML/텍스트)과 비교한다.

사용: python parser/verify_extract.py <규정집 디렉터리> <정답 디렉터리> <출력 csv>
정답은 parser/hwp_reference.py 로 만든다.

비교
 ① 표 밖 문장: 한글 HTML의 표 밖 <p> 와 우리 결과의 최상위 문단을 순서대로 비교
    - 다른 부분 분류: 버린 내용(머리말·꼬리말·캡션 등) / 자동 번호 / 누락 / 추가
 ② 표: 한글 HTML의 최상위 <table> 과 우리 최상위 표를 순서대로 비교 (개수, 행·열, 칸 글자)
 ③ 전체 글자 구성: 한글 텍스트와 우리 결과(표 안 포함)의 글자별 개수 비교 (순서 무관)
공백·줄바꿈·탭은 모두 무시한다.
"""
import collections
import csv
import difflib
import re
import sys
from pathlib import Path

from lxml import html as lhtml

sys.path.insert(0, str(Path(__file__).parent))
from hwp_extract import extract, flatten_text  # noqa: E402

WS = re.compile(r"[\s 　​﻿]+")
AUTO_NUM = re.compile(r"^(\d+[.)]|[가-하][.)]|[①-⑳]|\(\d+\)|[a-z][.)])")


def norm(s):
    return WS.sub("", s or "")


# ---------------------------------------------------------------- 정답(한글) 읽기
def html_doc(path):
    return lhtml.fromstring(open(path, "rb").read())


def html_paras(doc):
    return [norm(p.text_content()) for p in doc.xpath("//p[not(ancestor::table)]")]


def html_table_shape(t):
    """병합(rowspan/colspan)을 반영해 행·열 수를 계산하고 칸 글자를 순서대로 돌려준다."""
    rows = t.xpath("./tr|./tbody/tr|./thead/tr")
    occupied = collections.defaultdict(set)
    ncols, cells = 0, []
    for r, tr in enumerate(rows):
        c = 0
        for td in tr.xpath("./td|./th"):
            while c in occupied[r]:
                c += 1
            rs, cs = int(td.get("rowspan", 1) or 1), int(td.get("colspan", 1) or 1)
            for dr in range(rs):
                for dc in range(cs):
                    occupied[r + dr].add(c + dc)
            cells.append(norm(td.text_content()))
            c += cs
        ncols = max(ncols, max(occupied[r]) + 1 if occupied[r] else 0)
    return len(rows), ncols, cells


def html_tables(doc):
    return [html_table_shape(t) for t in doc.xpath("//table[not(ancestor::table)]")]


# ---------------------------------------------------------------- 우리 결과
def our_tables(blocks):
    out = []
    for b in blocks:
        if b["type"] != "table":
            continue
        rows = max([b["rows"]] + [c["row"] + c["rowspan"] for c in b["cells"]] or [0])
        cols = max([b["cols"]] + [c["col"] + c["colspan"] for c in b["cells"]] or [0])
        cells = [norm(flatten_text(c["blocks"], "")) for c in sorted(b["cells"], key=lambda c: (c["row"], c["col"]))]
        out.append((rows, cols, cells))
    return out


def all_text(blocks):
    return norm(flatten_text(blocks, ""))


# ---------------------------------------------------------------- 비교
def compare_paras(ref, ours, skipped_text):
    """ref, ours: 정규화된 문단 목록(빈 문단 제외). 카테고리별 글자 수를 돌려준다."""
    ref = [x for x in ref if x]
    ours = [x for x in ours if x]
    stat = collections.Counter(ref_chars=sum(map(len, ref)))
    examples = collections.defaultdict(list)
    sm = difflib.SequenceMatcher(None, ref, ours, autojunk=False)

    def miss(seg):
        if seg in skipped_text:
            k = "버린 내용"
        else:
            k = "누락"
        stat[k] += len(seg)
        if len(examples[k]) < 3:
            examples[k].append(seg[:40])

    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op == "equal":
            stat["일치"] += sum(len(x) for x in ref[i1:i2])
            continue
        a, b = ref[i1:i2], ours[j1:j2]
        if op == "replace":
            # 줄 단위로 짝지어 글자 단위로 다시 비교
            sa, sb = "".join(a), "".join(b)
            cm = difflib.SequenceMatcher(None, sa, sb, autojunk=False)
            for o2, x1, x2, y1, y2 in cm.get_opcodes():
                if o2 == "equal":
                    stat["일치"] += x2 - x1
                elif o2 in ("delete", "replace"):
                    seg = sa[x1:x2]
                    if AUTO_NUM.fullmatch(seg) or (AUTO_NUM.match(seg) and len(seg) <= 4):
                        stat["자동 번호"] += len(seg)
                        if len(examples["자동 번호"]) < 3:
                            examples["자동 번호"].append(sa[x1:x1 + 30])
                    else:
                        miss(seg)
                    if o2 == "replace":
                        stat["추가"] += y2 - y1
                        if len(examples["추가"]) < 3:
                            examples["추가"].append(sb[y1:y2][:40])
                else:  # insert
                    stat["추가"] += y2 - y1
                    if len(examples["추가"]) < 3:
                        examples["추가"].append(sb[y1:y2][:40])
        elif op == "delete":
            for seg in a:
                miss(seg)
        elif op == "insert":
            stat["추가"] += sum(map(len, b))
            if len(examples["추가"]) < 3:
                examples["추가"].append("".join(b)[:40])
    return stat, examples


def compare_tables(ref, ours):
    st = {"표_한글": len(ref), "표_우리": len(ours), "행열_다름": 0, "칸글자_일치율": None}
    ratios = []
    for (rr, rc, rcells), (orr, oc, ocells) in zip(ref, ours):
        if (rr, rc) != (orr, oc):
            st["행열_다름"] += 1
        a, b = "".join(rcells), "".join(ocells)
        if a or b:
            ratios.append(difflib.SequenceMatcher(None, a, b, autojunk=False).ratio() if len(a) + len(b) < 200000 else
                          sum((collections.Counter(a) & collections.Counter(b)).values()) / max(len(a), len(b)))
    if ratios:
        st["칸글자_일치율"] = sum(ratios) / len(ratios)
    return st


def compare_chars(ref_txt, ours_txt):
    a, b = collections.Counter(ref_txt), collections.Counter(ours_txt)
    common = sum((a & b).values())
    only_ref = (a - b).most_common(5)
    only_ours = (b - a).most_common(5)
    return common / max(1, sum(a.values())), only_ref, only_ours


def is_symbol(ch):
    """한글·영문·숫자·기본 문장부호가 아닌 글자(특수 기호, 원문자, 전각 문자, 한글 전용 기호 등)."""
    o = ord(ch)
    if 0xAC00 <= o <= 0xD7A3 or 0x3131 <= o <= 0x318E:  # 한글 음절·자모
        return False
    if ch.isascii() and (ch.isalnum() or ch in ".,:;()[]{}<>-+=/*%&'\"!?~_@#$^|\\`"):
        return False
    return True


def main(src_dir, ref_dir, out_csv):
    src_dir, ref_dir = Path(src_dir), Path(ref_dir)
    rows = []
    sym_ref, sym_ours = collections.Counter(), collections.Counter()
    for h in sorted(ref_dir.glob("*.html")):
        stem = h.stem
        src = next((p for p in (src_dir / "raw").rglob(stem + ".*")), None)
        txt = h.with_suffix(".txt")
        if src is None or not txt.exists():
            continue
        blocks, skipped = extract(src, with_skipped=True)
        skipped_text = norm(flatten_text(skipped, ""))
        doc = html_doc(h)
        pstat, pex = compare_paras(html_paras(doc), [norm(b["text"]) for b in blocks if b["type"] == "p"], skipped_text)
        tstat = compare_tables(html_tables(doc), our_tables(blocks))
        ref_txt = norm(open(txt, encoding="utf-16").read())
        ours_txt = all_text(blocks)
        cratio, only_ref, only_ours = compare_chars(ref_txt, ours_txt)
        sym_ref.update(c for c in ref_txt if is_symbol(c))
        sym_ours.update(c for c in ours_txt if is_symbol(c))
        rc = max(1, pstat["ref_chars"])
        rows.append({
            "file": stem,
            "표밖_일치율": round(pstat["일치"] / rc, 4),
            "누락_글자": pstat["누락"], "버린내용_글자": pstat["버린 내용"], "자동번호_글자": pstat["자동 번호"],
            "추가_글자": pstat["추가"],
            "누락_예": " | ".join(pex["누락"]), "추가_예": " | ".join(pex["추가"]),
            "자동번호_예": " | ".join(pex["자동 번호"]), "버린내용_예": " | ".join(pex["버린 내용"]),
            **tstat,
            "글자구성_일치율": round(cratio, 4),
            "한글에만_있는_글자": " ".join(f"{c}×{n}" for c, n in only_ref),
            "우리만_있는_글자": " ".join(f"{c}×{n}" for c, n in only_ours),
        })
    with open(out_csv, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    # 기호별 집계: 한글 텍스트 vs 우리 결과 (전체 문서 합계)
    sym_csv = Path(out_csv).with_name(Path(out_csv).stem + "_symbols.csv")
    with open(sym_csv, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["기호", "코드", "한글_개수", "우리_개수", "차이", "PUA(한글전용)"])
        for ch in sorted(set(sym_ref) | set(sym_ours), key=lambda c: -(sym_ref[c] + sym_ours[c])):
            o = ord(ch)
            pua = 0xE000 <= o <= 0xF8FF or o >= 0xF0000
            w.writerow([ch, f"U+{o:04X}", sym_ref[ch], sym_ours[ch], sym_ours[ch] - sym_ref[ch], "Y" if pua else ""])
    if len(rows) > 30:
        return
    for r in rows:
        print(f"{r['file'][:42]:42s} 표밖 {r['표밖_일치율']:.2%} 누락 {r['누락_글자']} 버림 {r['버린내용_글자']} "
              f"자동번호 {r['자동번호_글자']} 추가 {r['추가_글자']} | 표 {r['표_한글']}/{r['표_우리']} 행열다름 {r['행열_다름']} "
              f"칸 {r['칸글자_일치율'] if r['칸글자_일치율'] is None else round(r['칸글자_일치율'], 4)} | 글자구성 {r['글자구성_일치율']:.2%}")


if __name__ == "__main__":
    main(*sys.argv[1:4])
