"""규정 플랫폼이 보내는 JSON → 우리 파서 결과 모양(parser/split.py가 만드는 JSON).

  A안 (메인): 본문 전체가 HTML 하나 (`html`) → 줄(<p>)과 표로 바꾼 뒤 split.py가 조·항·호로 나눔
  B안:        조·항·호로 나눈 노드 (`body`·`addenda`·`appendices`) → 그대로 바꿈
바꾸고 나면 graph/load.py Builder가 HWP에서 온 데이터와 똑같이 그래프에 넣는다.
양식: sync/A안_schema.json, sync/B안_schema.json
"""
import json
import sys
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "parser"))
from split import Splitter, table_to_html, table_to_text  # noqa: E402

HERE = Path(__file__).resolve().parent
SCHEMAS = {"A": HERE / "A안_schema.json", "B": HERE / "B안_schema.json"}


def kind(data):
    """A안(html이 있음) / B안"""
    return "A" if isinstance(data, dict) and "html" in data else "B"


# ---------------------------------------------------------------- 검사
def validate(data):
    """칸 규칙(A안_schema.json 또는 B안_schema.json)에 안 맞으면 오류 목록, 맞으면 []"""
    import jsonschema
    schema = json.loads(SCHEMAS[kind(data)].read_text(encoding="utf-8"))
    errs = jsonschema.Draft202012Validator(schema).iter_errors(data)
    return [f"{'/'.join(map(str, e.absolute_path)) or '(맨 위)'}: {e.message}" for e in errs]


# ---------------------------------------------------------------- 표 HTML → 우리 표 모양
BR = "@@BR@@"  # 칸 안 줄 나눔(<br>) 표시. 글 안의 진짜 줄바꿈과 구분한다


class _TableReader(HTMLParser):
    """<table> HTML → {"rows","cols","cells":[{row,col,rowspan,colspan,blocks}]} (안쪽 표도 같은 모양으로)

    parser/split.py table_to_html의 반대: 칸 안 문단은 <br>로 이어져 있고, 안쪽 표 앞뒤의 <br> 하나는 구분용이다.
    """

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack = []  # 열려 있는 표들: {"rows": [[cell…]…], "cell": 지금 칸, "buf": 글}
        self.done = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "table":
            if self.stack and self.stack[-1]["cell"] is not None:
                self._flush(before_table=True)
            self.stack.append({"rows": [], "cell": None, "buf": []})
        elif not self.stack:
            return
        elif tag == "tr":
            self.stack[-1]["rows"].append([])
        elif tag in ("td", "th"):
            t = self.stack[-1]
            if not t["rows"]:
                t["rows"].append([])
            t["cell"] = {"rowspan": int(a.get("rowspan") or 1), "colspan": int(a.get("colspan") or 1), "blocks": []}
            t["buf"] = []
            t["rows"][-1].append(t["cell"])
        elif tag == "br" and self.stack[-1]["cell"] is not None:
            self.stack[-1]["buf"].append(BR)
        elif tag == "p" and self.stack[-1]["cell"] is not None and self.stack[-1]["buf"]:
            self.stack[-1]["buf"].append(BR)

    def handle_endtag(self, tag):
        if not self.stack:
            return
        if tag in ("td", "th"):
            self._flush()
            self.stack[-1]["cell"] = None
        elif tag == "table":
            t = self.stack.pop()
            tbl = _layout(t["rows"])
            if self.stack and self.stack[-1]["cell"] is not None:
                self.stack[-1]["cell"]["blocks"].append(tbl)
            else:
                self.done.append(tbl)

    def handle_data(self, data):
        if self.stack and self.stack[-1]["cell"] is not None:
            self.stack[-1]["buf"].append(data)

    def _flush(self, before_table=False):
        t = self.stack[-1]
        text = "".join(t["buf"])
        t["buf"] = []
        blocks = t["cell"]["blocks"]
        after_table = bool(blocks) and blocks[-1].get("type") == "table"
        if after_table and not text:
            return  # 칸이 안쪽 표로 끝남
        if after_table and text.startswith(BR):
            text = text[len(BR):]  # 안쪽 표 뒤 구분용 <br>
        if before_table and text.endswith(BR):
            text = text[:-len(BR)]  # 안쪽 표 앞 구분용 <br>
        if text or (blocks and not before_table):  # 칸 안 줄마다 문단 하나. 띄어쓰기는 원문 그대로
            blocks.extend({"type": "p", "text": line} for line in text.split(BR))


def _layout(rows):
    """행마다 칸 목록 → 칸마다 (행, 열) 자리. 위에서 내려온 합친 칸(rowspan) 자리는 건너뛴다."""
    taken, cells = set(), []
    for r, row in enumerate(rows):
        c = 0
        for cell in row:
            while (r, c) in taken:
                c += 1
            for dr in range(cell["rowspan"]):
                for dc in range(cell["colspan"]):
                    taken.add((r + dr, c + dc))
            cells.append({"row": r, "col": c, **cell})
            c += cell["colspan"]
    n_rows = max([len(rows)] + [x["row"] + x["rowspan"] for x in cells])
    n_cols = max([0] + [x["col"] + x["colspan"] for x in cells])
    return {"type": "table", "rows": n_rows, "cols": n_cols, "cells": cells}


def html_tables(html):
    """HTML 안의 맨 바깥 표들 → 우리 표 모양 목록"""
    r = _TableReader()
    r.feed(html or "")
    r.close()
    return r.done


# ---------------------------------------------------------------- A안: 본문 HTML → 줄·표 목록
_LINE_TAGS = {"p", "div", "li", "h1", "h2", "h3", "h4", "h5", "h6"}


class _DocReader(_TableReader):
    """본문 HTML → [{"type":"p","text":줄}, {"type":"table",…}] (원문 순서). split.py Splitter의 입력 모양.

    표 밖: <p>(div·li·h1~6도) 하나 = 줄 하나, <br>도 줄 나눔. HTML 소스의 줄바꿈은 띄어쓰기로 본다.
    표 안: _TableReader 그대로 (칸 안 <br> = 칸 안 문단).
    """

    def __init__(self):
        super().__init__()
        self.blocks, self.line = [], None

    def _end_line(self):
        if self.line is not None:
            for x in "".join(self.line).split("\n"):
                if x.strip():
                    self.blocks.append({"type": "p", "text": x})
        self.line = None

    def handle_starttag(self, tag, attrs):
        if not self.stack:
            if tag in _LINE_TAGS or tag == "table":
                self._end_line()
                if tag != "table":
                    self.line = []
            elif tag == "br":
                if self.line is None:
                    self.line = []
                self.line.append("\n")
        super().handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        super().handle_endtag(tag)
        if not self.stack:
            if tag == "table" and self.done:
                self.blocks.append(self.done.pop())
            elif tag in _LINE_TAGS:
                self._end_line()

    def handle_data(self, data):
        if self.stack:
            return super().handle_data(data)
        data = data.replace("\r", "").replace("\n", " ")
        if self.line is None:
            if not data.strip():
                return
            self.line = []
        self.line.append(data)


def html_blocks(html):
    """A안 본문 HTML → 줄·표 목록"""
    r = _DocReader()
    r.feed(html or "")
    r.close()
    r._end_line()
    return r.blocks


# ---------------------------------------------------------------- 노드 바꾸기
def _node(n):
    u = {"unit": n["unit"], "num": n.get("num"), "text": n.get("text") or "", "notes": [],
         "children": [_node(c) for c in n.get("children") or []]}
    if n.get("title") is not None:
        u["title"] = n["title"]
    if n.get("deleted"):
        u["status"] = "삭제"  # graph/load.py가 조의 is_deleted로 씀
    if n.get("table_html"):
        u["notes"] = [{"table": t} for t in html_tables(n["table_html"])]
    return u


def _appendix(a):
    tables = []
    for h in a.get("tables") or []:
        for t in html_tables(h):
            tables.append({"rows": t["rows"], "cols": t["cols"], "html": table_to_html(t), "text": table_to_text(t)})
    lines = [x for x in (a.get("text") or "").split("\n") if x.strip()]
    return {"kind": a["kind"], "num": a.get("num") or None, "title": a.get("title"), "related": a.get("related"),
            "header": f"[{a['kind']} {a.get('num') or ''}]".replace(" ]", "]"), "lines": lines, "tables": tables}


def to_parsed(data):
    """B안 JSON → 파서 결과 모양 dict (graph/load.py Builder 입력)"""
    return {
        "title": data["name"],
        "history": [{"kind": h.get("kind"), "date": h.get("date"), "reg_no": h.get("reg_no"), "raw": ""}
                    for h in data.get("history") or []],
        "agenda": [],
        "body": [_node(n) for n in data["body"]],
        "addenda": [{"header": a["header"], "kind": a.get("kind") or "", "date": a.get("date"),
                     "reg_no": a.get("reg_no"), "units": [_node(n) for n in a.get("children") or []]}
                    for a in data.get("addenda") or []],
        "appendices": [_appendix(a) for a in data.get("appendices") or []],
        "issues": [], "warnings": [], "head_other": [],
        "source": "platform",
    }


def to_parsed_a(data):
    """A안 JSON → 파서 결과 모양 dict. 조·항·호 나누기는 HWP 때와 같은 split.py"""
    doc = Splitter().split(html_blocks(data["html"]))
    doc["title"] = data["name"]
    doc["source"] = "platform-html"
    return doc


def to_doc(data):
    """A안·B안 어느 쪽이든 → 파서 결과 모양 dict"""
    return to_parsed_a(data) if kind(data) == "A" else to_parsed(data)
