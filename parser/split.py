"""전문(규정 원문) 추출 결과를 규정 구조 트리로 자르는 프로토타입 파서.

사용: python parser/split.py <추출 디렉터리> <출력 디렉터리>
 - <추출>/blocks/*.json, <추출>/survey.csv 를 읽음 (parser/survey.py 결과)
 - <출력>/<파일명>.json : 자른 결과 트리
 - <출력>/summary.csv   : 문서별 단위 수와 이상 개수

결과 트리:
  {title, history:[{kind,date,reg_no,raw}], agenda:[줄...],
   body:[unit...], addenda:[{header,kind,date,reg_no,units:[unit...]}], appendices:[{kind,num,title,related,header,lines,tables:[{rows,cols,html,text}]}],
   issues:[{type,where,text}]}
  unit = {unit: 장|절|관|조|항|호|목|세목, num, title?, text, status?, notes:[], children:[unit...]}
"""
import csv
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from hwp_extract import flatten_text  # noqa: E402

CIRCLED = "①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳㉑㉒㉓㉔㉕㉖㉗㉘㉙㉚㉛㉜㉝㉞㉟"
DINGBAT = "➀➁➂➃➄➅➆➇➈➉"  # ①과 모양만 같은 다른 문자
DOUBLE = "⓵⓶⓷⓸⓹⓺⓻⓼⓽⓾"  # 이중 원 숫자(⓶ 등)도 항으로 쓰인 경우가 있다
KOR = "가나다라마바사아자차카타파하"

RE_JANG = re.compile(r"^제\s*(\d+)\s*(장|절|관)\s+(.{0,40})$")
RE_JO = re.compile(
    r"^제\s*(\d+)\s*조\s*(?:의\s*(\d+)|(\d+))?\s*[\(（【\[]([^)）】\]]{0,60})[\)）】\]]\s*(.*)$")
RE_JO_DEL = re.compile(r"^제\s*(\d+)\s*조\s*(?:의\s*(\d+))?\s*[<〈【\[(]?\s*삭\s*제")
RE_HANG = re.compile(rf"^([{CIRCLED}{DINGBAT}{DOUBLE}])\s*(.*)$")
RE_HANG_PAREN = re.compile(r"^\((\d+)\)\s*(.*)$")
# 반각 "." 뒤 숫자는 소수(3.5년)일 수 있어 제외, 전각 "．"는 소수에 안 쓰이므로 허용 (예: "1．1인 연구")
RE_HO = re.compile(r"^(\d+)\s*(?:\.(?!\d)|．)\s*(.*)$")
RE_MOK = re.compile(rf"^([{KOR}])\s*[.．]\s*(.*)$")
RE_SEMOK = re.compile(r"^(\d+)\)\s*(.*)$")
RE_NOTE = re.compile(r"^[<〈\[［]\s*(본조신설|전문개정|개정|신설|삭제|종전)[^>〉\]］]*[>〉\]］]$")
RE_TABLE_NOTE = re.compile(r"^([<〈\[［(]\s*주\s*[>〉\]］)]|※|주\s*[:：)])")
RE_BUCHIK = re.compile(r"^부\s*칙\s*(.*)$")
RE_APPENDIX = re.compile(r"^[\[［<〔【■]\s*별\s*[표지]|^별\s*[표지]\s*(제\s*)?\d+\s*(호)?\s*(서식)?\s*[\]］>〕】]?\s*$")
RE_AGENDA = re.compile(r"^1\s*\.\s*(개정|제정|폐지)\s*(사유|이유)")
RE_HISTORY_LINE = re.compile(r"(제정|개정|폐지)\D{0,12}\d{4}\s*[.\-]|\d{4}\s*[.\-]\s*\d{1,2}\s*[.\-]\s*\d{1,2}\.?\s*(제정|개정)")
# 연도 뒤 마침표가 빠진 경우(2014 8. 28.)도 허용
RE_DATE = re.compile(r"(\d{4})\s*[.\-년]?\s*(\d{1,2})\s*[.\-월]?\s*(\d{1,2})(?!\d)")
RE_KIND = re.compile(r"(\d+\s*차\s*(?:일부|전부)?\s*개정|전부\s*개정|일부\s*개정|개정|제정|폐지)")
RE_REGNO = re.compile(r"제\s*0*(\d+)\s*호")
# 문장 끝(…다. / …함.) 뒤에 바로 다음 항(②~) 또는 호(N. )가 이어 붙은 경우 줄을 나눈다
RE_INLINE_SPLIT = re.compile(
    rf"(?<=[다함음임]\.)\s*(?=[{CIRCLED[1:]}{DINGBAT[1:]}{DOUBLE[1:]}])|(?<=[다함음임]\.)\s+(?=\d{{1,2}}\s*[.．]\s)")
RE_AMEND_OPEN = re.compile(r"다음과\s*같이\s*(일부\s*)?개정한다|을\s*폐지한다|를\s*폐지한다")


def circled_num(ch):
    if ch in CIRCLED:
        return CIRCLED.index(ch) + 1
    if ch in DOUBLE:
        return DOUBLE.index(ch) + 1
    return DINGBAT.index(ch) + 1


def new_unit(unit, num, text="", title=None):
    u = {"unit": unit, "num": num, "text": text.strip(), "notes": [], "children": []}
    if title is not None:
        u["title"] = title.strip()
    return u


def parse_history(lines):
    """머리의 제·개정 이력 줄들 → 항목 목록 (한 줄에 여러 개 가능)."""
    out = []
    for line in lines:
        dates = list(RE_DATE.finditer(line))
        for i, d in enumerate(dates):
            seg_start = dates[i - 1].end() if i else 0
            seg_end = dates[i + 1].start() if i + 1 < len(dates) else len(line)
            before = line[seg_start:d.start()]
            after = line[d.end():seg_end]
            kinds = RE_KIND.findall(before) or RE_KIND.findall(after[:12])
            regno = RE_REGNO.search(after)
            out.append({
                "kind": re.sub(r"\s+", "", kinds[-1]) if kinds else "",
                "date": f"{d.group(1)}-{int(d.group(2)):02d}-{int(d.group(3)):02d}",
                "reg_no": int(regno.group(1)) if regno else None,
                "raw": (before + d.group(0) + after).strip(),
            })
    return out


def parse_addendum_header(text):
    h = parse_history([text])
    return h[0] if h else {"kind": "", "date": None, "reg_no": None, "raw": text}


class Splitter:
    def __init__(self):
        self.issues = []    # 잘리지 않거나 구조가 의심스러운 경우
        self.warnings = []  # 원문 자체의 번호 건너뜀·중복 (원문 그대로 자르고 기록만)

    def issue(self, typ, where, text):
        self.issues.append({"type": typ, "where": where, "text": text[:80]})

    def warn(self, typ, where, text):
        self.warnings.append({"type": typ, "where": where, "text": text[:80]})

    # ---------------------------------------------------------------- 본문
    def parse_body(self, lines, zone="본문"):
        root = []
        grp = None  # 현재 장/절
        jo = hang = ho = mok = cur = None
        last_jo = 0
        note_mode = False
        for raw in lines:
            if isinstance(raw, dict):  # 표: 현재 단위에 붙인다
                if cur:
                    cur["notes"].append({"table": raw["table"]})
                continue
            t = raw.strip()
            if not t:
                continue
            m = RE_JANG.match(t)
            if m and not RE_JO.match(t):
                g = new_unit(m.group(2), int(m.group(1)), title=m.group(3))
                if m.group(2) == "장" or grp is None:
                    root.append(g)
                else:
                    # 절/관은 직전 장 아래
                    parent = next((u for u in reversed(root) if u["unit"] == "장"), None)
                    (parent["children"] if parent else root).append(g)
                grp, jo, hang, ho, mok, cur = g, None, None, None, None, g
                note_mode = False
                continue
            m = RE_JO.match(t)
            md = RE_JO_DEL.match(t) if not m else None
            if m or md:
                note_mode = False
                mm = m or md
                n = int(mm.group(1))
                branch = mm.group(2) or (m.group(3) if m else None)
                num = f"{n}의{branch}" if branch else str(n)
                if n < last_jo and not branch:
                    self.issue("조 번호 역행", f"{zone} 제{last_jo}조→제{num}조", t)
                last_jo = max(last_jo, n)
                if m:
                    jo = new_unit("조", num, title=m.group(4))
                    rest = m.group(5)
                else:
                    jo = new_unit("조", num, text=t)
                    jo["status"] = "삭제"
                    rest = ""
                (grp["children"] if grp else root).append(jo)
                hang = ho = mok = None
                cur = jo
                if rest:
                    hm = RE_HANG.match(rest)
                    om = RE_HO.match(rest)
                    if hm:
                        hang = new_unit("항", circled_num(hm.group(1)), hm.group(2))
                        jo["children"].append(hang)
                        cur = hang
                    elif om and om.group(1) == "1":
                        # 조 제목 줄에 1호가 바로 붙은 경우
                        ho = new_unit("호", 1, om.group(2))
                        jo["children"].append(ho)
                        cur = ho
                    else:
                        jo["text"] = rest.strip()
                continue
            if RE_NOTE.match(t):
                (cur or {"notes": []})["notes"].append(t)
                continue
            # 표 아래 주석(<주> 1. … 2. …, ※ …)은 호가 아니라 현재 단위의 주석
            if RE_TABLE_NOTE.match(t):
                note_mode = True
            if note_mode and not (RE_HANG.match(t) or RE_JO.match(t)):
                if cur:
                    cur["notes"].append(t)
                continue
            note_mode = False
            m = RE_HANG.match(t) or RE_HANG_PAREN.match(t)
            if m:
                if jo is None:
                    self.issue("조 없이 항", zone, t)
                    continue
                n = circled_num(m.group(1)) if RE_HANG.match(t) else int(m.group(1))
                if n == 2 and hang is None and jo["text"]:
                    # ① 표시 없이 조 문장이 1항 역할을 하는 경우
                    hang = new_unit("항", 1, jo["text"])
                    hang["notes"].append("원문에 ① 표시 없음")
                    jo["text"] = ""
                    jo["children"].insert(0, hang)
                expect = (hang["num"] + 1) if hang else 1
                if n != expect:
                    self.warn("원문 항 번호 건너뜀/중복", f"{zone} 제{jo['num']}조 {expect - 1}→{n}", t)
                hang = new_unit("항", n, m.group(2))
                if n != expect:
                    hang["notes"].append(f"원문 번호 이상: 앞 번호 {expect - 1} 다음 {n}")
                jo["children"].append(hang)
                ho = mok = None
                cur = hang
                continue
            m = RE_HO.match(t)
            if m and (jo is not None):
                n = int(m.group(1))
                expect = (ho["num"] + 1) if ho else 1
                parent = hang or jo
                if n != expect:
                    self.warn("원문 호 번호 건너뜀/중복", f"{zone} 제{jo['num']}조 {expect - 1}→{n}", t)
                ho = new_unit("호", n, m.group(2))
                if n != expect:
                    ho["notes"].append(f"원문 번호 이상: 앞 번호 {expect - 1} 다음 {n}")
                parent["children"].append(ho)
                mok = None
                cur = ho
                continue
            m = RE_MOK.match(t)
            if m and ho is not None:
                letter = m.group(1)
                expect = KOR[(KOR.index(mok["num"]) + 1)] if mok and mok["num"] in KOR[:-1] else "가"
                if letter != expect:
                    self.warn("원문 목 순서 건너뜀/중복", f"{zone} 제{jo['num']}조 {ho['num']}호 →{letter}", t)
                mok = new_unit("목", letter, m.group(2))
                ho["children"].append(mok)
                cur = mok
                continue
            m = RE_SEMOK.match(t)
            if m and (mok or ho) is not None:
                u = new_unit("세목", int(m.group(1)), m.group(2))
                (mok or ho)["children"].append(u)
                cur = u
                continue
            # 이어지는 문장
            if cur is None:
                self.issue("소속 없는 줄", zone, t)
                continue
            cur["text"] = (cur["text"] + " " + t).strip()
        return root

    # ---------------------------------------------------------------- 부칙
    def parse_addendum(self, header, lines):
        info = parse_addendum_header(header)
        ad = {"header": header.strip(), "kind": info["kind"], "date": info["date"],
              "reg_no": info["reg_no"], "units": []}
        has_jo = any(RE_JO.match(x.strip()) for x in lines if isinstance(x, str))
        jo = hang = ho = cur = None
        amend = False  # 다른 규정 개정 지시문 묶기
        for raw in lines:
            if isinstance(raw, dict):
                if cur:
                    cur["notes"].append({"table": raw["table"]})
                continue
            t = raw.strip()
            if not t:
                continue
            m = RE_JO.match(t)
            if m and has_jo:
                n = int(m.group(1))
                prev = int(re.match(r"\d+", jo["num"]).group()) if jo and jo["unit"] == "조" else 0
                if not amend or n == prev + 1:
                    jo = new_unit("조", str(n) + (f"의{m.group(2)}" if m.group(2) else ""), title=m.group(4))
                    ad["units"].append(jo)
                    hang = ho = None
                    cur = jo
                    amend = bool(re.search(r"다른|개정|폐지", m.group(4))) and "시행" not in m.group(4)
                    rest = m.group(5)
                    if rest:
                        hm = RE_HANG.match(rest)
                        if hm:
                            hang = new_unit("항", circled_num(hm.group(1)), hm.group(2))
                            jo["children"].append(hang)
                            cur = hang
                        else:
                            jo["text"] = rest
                    if RE_AMEND_OPEN.search(t):
                        amend = True
                    continue
            hm = RE_HANG.match(t)
            if hm and not has_jo:
                # 부칙에 제N조가 없으면 ①(시행일) / ① 을 부칙의 조로 본다
                tm = re.match(r"^[\(（]([^)）]{1,30})[\)）]\s*(.*)$", hm.group(2))
                jo = new_unit("조", str(circled_num(hm.group(1))),
                              text=tm.group(2) if tm else hm.group(2),
                              title=tm.group(1) if tm else None)
                ad["units"].append(jo)
                hang = ho = None
                cur = jo
                amend = bool(RE_AMEND_OPEN.search(t))
                continue
            if hm and jo is not None and (not amend or RE_AMEND_OPEN.search(t)):
                hang = new_unit("항", circled_num(hm.group(1)), hm.group(2))
                jo["children"].append(hang)
                ho = None
                cur = hang
                if RE_AMEND_OPEN.search(t):
                    amend = True
                continue
            m = RE_HO.match(t)
            if m and not amend and jo is not None:
                ho = new_unit("호", int(m.group(1)), m.group(2))
                (hang or jo)["children"].append(ho)
                cur = ho
                continue
            if RE_AMEND_OPEN.search(t):
                amend = True
            if cur is None:
                # 조 없이 문장만 있는 부칙
                jo = new_unit("문장", None, t)
                ad["units"].append(jo)
                cur = jo
                continue
            cur["text"] = (cur["text"] + " " + t).strip()
        return ad

    # ---------------------------------------------------------------- 문서
    def split(self, blocks):
        # 문단(줄)과 표를 순서대로 펼친다
        seq = []
        for b in blocks:
            if b["type"] == "p":
                for x in b["text"].split("\n"):
                    seq.extend(RE_INLINE_SPLIT.split(x))
            else:
                seq.append({"table": b})
        lines = [x for x in seq if isinstance(x, dict) or x.strip()]
        texts = [(i, x.strip()) for i, x in enumerate(lines) if isinstance(x, str)]

        doc = {"title": "", "history": [], "agenda": [], "body": [], "addenda": [],
               "appendices": [], "issues": self.issues, "warnings": self.warnings}

        # 1) 앞에 붙은 개정·폐지 안건 떼기
        start = 0
        if any(RE_AGENDA.match(t) for _, t in texts[:40]):
            for k, (i, t) in enumerate(texts):
                nxt = [tt for _, tt in texts[k + 1:k + 3]]
                if i > 0 and not RE_HISTORY_LINE.search(t) and any(RE_HISTORY_LINE.search(n) for n in nxt[:1]) \
                        and not RE_JO.match(t) and not RE_BUCHIK.match(t) and len(t) < 80:
                    start = i
                    break
            doc["agenda"] = [x for x in lines[:start] if isinstance(x, str)]
            if start == 0:
                self.issue("안건과 원문 경계 못 찾음", "머리", texts[0][1])
        lines = lines[start:]

        # 2) 구역 경계 찾기: 머리 | 본문 | 부칙 | 별표·별지
        def first(pred, lo=0):
            for i in range(lo, len(lines)):
                x = lines[i]
                if isinstance(x, str) and pred(x.strip()):
                    return i
            return len(lines)

        body_i = first(lambda t: bool(RE_JO.match(t) or RE_JO_DEL.match(t) or RE_JANG.match(t)))
        bu_i = first(lambda t: bool(RE_BUCHIK.match(t)) and len(t) < 80, body_i)
        app_i = first(lambda t: bool(RE_APPENDIX.match(t)) and len(t) < 60, bu_i)

        head = [x.strip() for x in lines[:body_i] if isinstance(x, str)]
        # 제·개정 이력이 테두리 상자(표) 안에 들어 있는 문서가 많다
        head_tables = [flatten_text([x["table"]], " ") for x in lines[:body_i] if isinstance(x, dict)]
        if head:
            doc["title"] = head[0]
            doc["history"] = parse_history(head[1:] + [t for t in head_tables if t.strip()])
            # 이력이 아닌 머리 줄(제정문 "…을 다음과 같이 제정한다." 등)도 버리지 않고 남긴다
            doc["head_other"] = [t for t in head[1:] if not RE_DATE.search(t)]
            if not doc["history"]:
                self.issue("제·개정 이력 없음", "머리", " / ".join(head[:3]))
        else:
            self.issue("머리 없음", "머리", "")
        if body_i == len(lines):
            self.issue("조문 없음", "본문", "")

        doc["body"] = self.parse_body(lines[body_i:bu_i])

        # 3) 부칙: 헤더마다 나누기
        cur_h, cur_lines = None, []
        for x in lines[bu_i:app_i]:
            if isinstance(x, str) and RE_BUCHIK.match(x.strip()) and len(x.strip()) < 80:
                if cur_h is not None:
                    doc["addenda"].append(self.parse_addendum(cur_h, cur_lines))
                cur_h, cur_lines = x, []
            else:
                cur_lines.append(x)
        if cur_h is not None:
            doc["addenda"].append(self.parse_addendum(cur_h, cur_lines))
        if not doc["addenda"] and body_i < len(lines):
            self.issue("부칙 없음", "부칙", "")

        # 4) 별표·별지: 표는 화면용 html과 LLM용 text 두 가지로 저장
        for x in lines[app_i:]:
            if isinstance(x, str) and RE_APPENDIX.match(x.strip()) and len(x.strip()) < 60:
                doc["appendices"].append(new_appendix(x.strip()))
            elif doc["appendices"]:
                if isinstance(x, dict):
                    tbl = x["table"]
                    doc["appendices"][-1]["tables"].append(
                        {"rows": tbl["rows"], "cols": tbl["cols"],
                         "html": table_to_html(tbl), "text": table_to_text(tbl)})
                else:
                    doc["appendices"][-1]["lines"].append(x.strip())
        for a in doc["appendices"]:
            finish_appendix(a)
        return doc


# ---------------------------------------------------------------- 별표·별지
RE_APP_KIND = re.compile(r"별\s*([표지])")
# "별표 1", "별지 제3-1호", "별지 제10호의2 서식" → 1, 3-1, 10의2
RE_APP_NUM = re.compile(r"별\s*[표지]\s*(?:서\s*식\s*)?(?:제\s*)?(\d+)\s*(?:호\s*)?(?:([-의])\s*(\d+))?")
RE_APP_REL = re.compile(r"[(\[（［]?\s*(제\s*\d+\s*조(?:\s*의\s*\d+)?[^()\[\]（）［］<>]{0,30}?)\s*관\s*련\s*[)\]）］]?")
RE_APP_NOTE = re.compile(r"[<〈][^>〉]*[>〉]")


def new_appendix(header):
    k, m = RE_APP_KIND.search(header), RE_APP_NUM.search(header)
    num = (m.group(1) + (m.group(2) + m.group(3) if m.group(3) else "")) if m else None
    return {"kind": "별" + k.group(1) if k else "별표", "num": num,
            "title": None, "related": None, "header": header, "lines": [], "tables": []}


def finish_appendix(a):
    """제목·관련 조를 머리줄 또는 첫 줄에서 뽑는다."""
    cands = [a["header"]] + a["lines"][:2]
    for t in cands:
        m = RE_APP_REL.search(t)
        if m:
            a["related"] = re.sub(r"\s+", " ", m.group(1)).strip()
            break
    # 제목: 머리줄의 [별표 N] 뒤 글, 없으면 첫 줄 (관련 조·<신설 …> 표시는 뺀다)
    def clean(t):
        t = RE_APP_NOTE.sub("", RE_APP_REL.sub("", t))
        return re.sub(r"\s+", " ", t).strip(" -·")
    rest = clean(re.sub(r"^.*?별\s*[표지][^\]］>〕】]*[\]］>〕】]", "", a["header"], count=1))
    if rest and not RE_APPENDIX.match(rest):
        a["title"] = rest
    elif a["lines"]:
        a["title"] = clean(a["lines"][0]) or None


def _cell_text(c, sep):
    return flatten_text(c["blocks"], sep).strip()


def table_to_html(tbl):
    """합친 칸(rowspan/colspan)을 그대로 살린 html 표."""
    from html import escape
    by_row = {}
    for c in tbl["cells"]:
        by_row.setdefault(c["row"], []).append(c)
    out = ["<table>"]
    for r in sorted(by_row):
        out.append("<tr>")
        for c in sorted(by_row[r], key=lambda c: c["col"]):
            span = ""
            if c.get("rowspan", 1) > 1:
                span += f' rowspan="{c["rowspan"]}"'
            if c.get("colspan", 1) > 1:
                span += f' colspan="{c["colspan"]}"'
            inner = []
            for b in c["blocks"]:
                inner.append(escape(b["text"]) if b["type"] == "p" else table_to_html(b))
            out.append(f"<td{span}>" + "<br>".join(inner) + "</td>")
        out.append("</tr>")
    out.append("</table>")
    return "".join(out)


def table_to_text(tbl):
    """LLM·임베딩용 마크다운 표. 합친 칸은 덮는 칸마다 같은 글을 반복해 넣는다."""
    rows = max([tbl["rows"]] + [c["row"] + c.get("rowspan", 1) for c in tbl["cells"]] or [0])
    cols = max([tbl["cols"]] + [c["col"] + c.get("colspan", 1) for c in tbl["cells"]] or [0])
    grid = [["" for _ in range(cols)] for _ in range(rows)]
    for c in tbl["cells"]:
        t = re.sub(r"\s+", " ", _cell_text(c, " ")).replace("|", "\\|")
        for r in range(c["row"], c["row"] + c.get("rowspan", 1)):
            for k in range(c["col"], c["col"] + c.get("colspan", 1)):
                grid[r][k] = t
    if not grid:
        return ""
    lines = ["| " + " | ".join(grid[0]) + " |", "|" + "---|" * cols]
    lines += ["| " + " | ".join(row) + " |" for row in grid[1:]]
    return "\n".join(lines)


def count_units(units, acc):
    for u in units:
        acc[u["unit"]] = acc.get(u["unit"], 0) + 1
        count_units(u["children"], acc)
    return acc


def main(extracted, out):
    extracted, out = Path(extracted), Path(out)
    out.mkdir(parents=True, exist_ok=True)
    survey = list(csv.DictReader(open(extracted / "survey.csv", encoding="utf-8-sig")))
    docs = [r for r in survey if r["kind"] == "전문" and r["status"] == "ok"]
    rows = []
    for r in docs:
        stem = Path(r["file"]).stem
        blocks = json.loads((extracted / "blocks" / (stem + ".json")).read_text(encoding="utf-8"))
        doc = Splitter().split(blocks)
        (out / (stem + ".json")).write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
        c = count_units(doc["body"], {})
        rows.append({
            "file": stem, "article_no": r["article_no"], "date": r["date"],
            "title": doc["title"][:40], "history": len(doc["history"]),
            "agenda_lines": len(doc["agenda"]),
            "조": c.get("조", 0), "항": c.get("항", 0), "호": c.get("호", 0), "목": c.get("목", 0),
            "세목": c.get("세목", 0), "장절": c.get("장", 0) + c.get("절", 0) + c.get("관", 0),
            "부칙": len(doc["addenda"]), "별표별지": len(doc["appendices"]),
            "issues": len(doc["issues"]),
            "issue_types": ";".join(sorted({i["type"] for i in doc["issues"]})),
            "warnings": len(doc["warnings"]),
        })
    with open(out / "summary.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    print(f"parsed {len(rows)} docs, clean {sum(r['issues'] == 0 for r in rows)}")


if __name__ == "__main__":
    main(*sys.argv[1:3])
