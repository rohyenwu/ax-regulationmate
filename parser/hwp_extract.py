"""HWP(5.x 바이너리) / HWPX 문서에서 문단과 표를 블록 단위로 추출한다.

출력 블록 형식:
  {"type": "p", "text": "..."}
  {"type": "table", "rows": R, "cols": C, "cells": [{"row", "col", "rowspan", "colspan", "blocks": [...]}]}
"""
import re
import struct
import zipfile
import zlib

import olefile
from lxml import etree

# ---------------------------------------------------------------- HWP 5.x

TAG_NUMBERING = 23
TAG_BULLET = 24
TAG_PARA_SHAPE = 25
TAG_PARA_HEADER = 66
TAG_PARA_TEXT = 67
TAG_CTRL_HEADER = 71
TAG_LIST_HEADER = 72
TAG_TABLE = 77
TAG_MEMO_LIST = 93  # 메모(검토용 말풍선): 본문이 아니다

# 확장/인라인 컨트롤 문자는 8 wchar(16바이트)를 차지한다
_WIDE_CTRL = {1, 2, 3, 4, 5, 6, 7, 8, 9, 11, 12, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23}


def _iter_records(data):
    pos, n = 0, len(data)
    while pos + 4 <= n:
        (hdr,) = struct.unpack_from("<I", data, pos)
        pos += 4
        tag, level, size = hdr & 0x3FF, (hdr >> 10) & 0x3FF, (hdr >> 20) & 0xFFF
        if size == 0xFFF:
            (size,) = struct.unpack_from("<I", data, pos)
            pos += 4
        yield tag, level, data[pos:pos + size]
        pos += size


def _decode_para_text(payload):
    out, i, n = [], 0, len(payload) // 2
    while i < n:
        (ch,) = struct.unpack_from("<H", payload, i * 2)
        if ch < 32:
            if ch in _WIDE_CTRL:
                i += 8
                continue
            if ch == 9:
                out.append("\t")
            elif ch == 10:
                out.append("\n")  # 문단 내 강제 줄바꿈(Shift+Enter)
            elif ch == 24:
                pass  # 숨은 하이픈: 줄 끝에서 단어가 잘릴 때만 보이는 글자라 한글도 텍스트로 내보내지 않는다
            elif ch in (30, 31):
                out.append(" ")
            i += 1
            continue
        out.append(chr(ch))
        i += 1
    # 서로게이트 쌍(BMP 밖 문자)을 실제 문자로 합친다
    return "".join(out).encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")


def _roman(n):
    vals = [(1000, "M"), (900, "CM"), (500, "D"), (400, "CD"), (100, "C"), (90, "XC"),
            (50, "L"), (40, "XL"), (10, "X"), (9, "IX"), (5, "V"), (4, "IV"), (1, "I")]
    out = ""
    for v, s in vals:
        while n >= v:
            out += s
            n -= v
    return out


# 기호 글꼴(Wingdings 등) 전용 문자로 저장된 글머리표 → 한글이 내보내는 표준 문자
_SYMBOL_BULLET = {0xF09F: "●", 0xF06C: "●", 0xF0B7: "•", 0xF0A7: "▪", 0xF06E: "■",
                  0xF075: "◆", 0xF076: "❖", 0xF0D8: "➢", 0xF0FC: "✓", 0xF0A8: "◻"}
_KOR = "가나다라마바사아자차카타파하"
_JAMO = "ㄱㄴㄷㄹㅁㅂㅅㅇㅈㅊㅋㅌㅍㅎ"


def _num_text(n, shape):
    """한글 번호 모양 코드 → 번호 글자."""
    if shape == 1 and 1 <= n <= 20:
        return chr(0x2460 + n - 1)          # ① ②
    if shape == 2:
        return _roman(n)                     # I II
    if shape == 3:
        return _roman(n).lower()             # i ii
    if shape == 4:
        return chr(ord("A") + (n - 1) % 26)
    if shape == 5:
        return chr(ord("a") + (n - 1) % 26)
    if shape == 8:
        return _KOR[(n - 1) % len(_KOR)]     # 가 나 다
    if shape == 9 and 1 <= n <= 14:
        return chr(0x326E + n - 1)           # ㉮ ㉯
    if shape == 10:
        return _JAMO[(n - 1) % len(_JAMO)]   # ㄱ ㄴ
    if shape == 11 and 1 <= n <= 14:
        return chr(0x3260 + n - 1)           # ㉠ ㉡
    return str(n)


class _Numbering:
    """문단 번호·글머리표: 한글이 화면에만 그리고 글자로 저장하지 않는 번호를 다시 만든다.

    DocInfo의 PARA_SHAPE(문단 머리 종류·수준·번호 ID), NUMBERING(수준별 번호 형식 "^1." 등),
    BULLET(글머리표 문자)을 읽고, 본문 문단마다 번호 ID·수준별로 번호를 센다.
    """

    def __init__(self, docinfo):
        self.shapes, self.numbering, self.bullets = [], {}, {}
        for tag, _lvl, p in _iter_records(docinfo):
            if tag == TAG_PARA_SHAPE and len(p) >= 32:
                attr = struct.unpack_from("<I", p, 0)[0]
                self.shapes.append(((attr >> 23) & 3, (attr >> 25) & 7, struct.unpack_from("<H", p, 30)[0]))
            elif tag == TAG_PARA_SHAPE:
                self.shapes.append((0, 0, 0))
            elif tag == TAG_NUMBERING:
                self.numbering[len(self.numbering) + 1] = self._parse_numbering(p)
            elif tag == TAG_BULLET and len(p) >= 14:
                ch = p[12:14].decode("utf-16-le", "replace")
                self.bullets[len(self.bullets) + 1] = _SYMBOL_BULLET.get(ord(ch), ch)
        self.counts = {}

    @staticmethod
    def _parse_numbering(p):
        pos, levels = 0, []
        for _ in range(7):
            if pos + 14 > len(p):
                break
            attr = struct.unpack_from("<I", p, pos)[0]
            pos += 12
            n = struct.unpack_from("<H", p, pos)[0]
            pos += 2
            levels.append(((attr >> 5) & 0xF, p[pos:pos + 2 * n].decode("utf-16-le", "replace")))
            pos += 2 * n
        start = struct.unpack_from("<H", p, pos)[0] if pos + 2 <= len(p) else 1
        starts = [max(start, 1)] * 7
        if pos + 2 + 28 <= len(p):  # 5.0.2.5 이후: 수준별 시작 번호
            starts = [max(v, 1) for v in struct.unpack_from("<7I", p, pos + 2)]
        return levels, starts

    def prefix(self, shape_id):
        """이 문단 앞에 한글이 그리는 번호(없으면 "")를 돌려주고 번호를 하나 센다."""
        if shape_id >= len(self.shapes):
            return ""
        head, lvl, nid = self.shapes[shape_id]
        if head == 3:  # 글머리표
            ch = self.bullets.get(nid, "")
            return ch + " " if ch.strip() else ""
        if head != 2 or nid not in self.numbering:  # 번호 문단만 (개요 번호는 본문에서 쓰이지 않음)
            return ""
        levels, starts = self.numbering[nid]
        counts = self.counts.setdefault(nid, [0] * 7)
        counts[lvl] += 1
        for d in range(lvl + 1, 7):
            counts[d] = 0  # 하위 수준은 다시 처음부터
        if lvl >= len(levels):
            return ""
        _shape, fmt = levels[lvl]

        def sub(m):
            k = int(m.group(1)) - 1
            if k >= len(levels):
                return ""
            n = counts[k] + starts[k] - 1 if counts[k] else starts[k]
            return _num_text(n, levels[k][0])

        text = re.sub(r"\^(\d)", sub, fmt)
        return text + " " if text.strip() else ""


class _Ctx:
    """블록을 쌓는 컨테이너(본문 또는 표 셀) 스택."""

    def __init__(self):
        self.root = []
        self.stack = []  # (level, kind, obj)
        self.skipped = []  # 버린 내용(머리말/꼬리말/쪽번호/표 캡션) - 검증용으로만 모은다

    def current(self):
        for _lvl, kind, obj in reversed(self.stack):
            if kind == "cell":
                return obj["blocks"]
            if kind == "caption":
                return obj.setdefault("caption", [])  # 표 제목(캡션)은 표에 붙여 둔다
            if kind == "skip":
                return self.skipped  # 머리말/꼬리말/쪽번호 등은 본문에서 버린다
        return self.root

    def pop_to(self, level, inclusive=True):
        while self.stack and (self.stack[-1][0] >= level if inclusive else self.stack[-1][0] > level):
            self.stack.pop()


def _parse_section(data, numbering=None):
    ctx = _Ctx()
    prev_tag = None
    for tag, level, payload in _iter_records(data):
        after_memo, prev_tag = prev_tag == TAG_MEMO_LIST, tag
        if tag == TAG_PARA_HEADER:
            # 셀/리스트 내부 문단은 LIST_HEADER와 같은 레벨에 온다
            ctx.pop_to(level, inclusive=False)
            prefix = ""
            if numbering is not None and len(payload) >= 10:
                prefix = numbering.prefix(struct.unpack_from("<H", payload, 8)[0])
            ctx.current().append({"type": "p", "text": "", "_prefix": prefix})
        elif tag == TAG_PARA_TEXT:
            blocks = ctx.current()
            if blocks and blocks[-1]["type"] == "p":
                b = blocks[-1]
                b["text"] += b.pop("_prefix", "") + _decode_para_text(payload)
        elif tag == TAG_CTRL_HEADER:
            ctx.pop_to(level)
            ctrl_id = payload[:4][::-1].decode("latin-1", "replace") if len(payload) >= 4 else ""
            if ctrl_id == "tbl ":
                tbl = {"type": "table", "rows": 0, "cols": 0, "cells": [], "_ready": False}
                # 표는 자신을 포함하는 문단 뒤에 위치시킨다
                ctx.current().append(tbl)
                ctx.stack.append((level, "table", tbl))
            elif ctrl_id in ("head", "foot", "pgnp"):
                ctx.stack.append((level, "skip", None))
            else:
                ctx.stack.append((level, "ctrl", None))
        elif tag == TAG_TABLE:
            ctx.pop_to(level)  # 캡션 리스트가 먼저 나온 경우 닫는다
            if ctx.stack and ctx.stack[-1][1] == "table" and len(payload) >= 8:
                tbl = ctx.stack[-1][2]
                tbl["rows"], tbl["cols"] = struct.unpack_from("<HH", payload, 4)
                tbl["_ready"] = True
        elif tag == TAG_LIST_HEADER:
            ctx.pop_to(level)
            parent = ctx.stack[-1] if ctx.stack else None
            if after_memo:
                ctx.stack.append((level, "skip", None))  # 메모 내용은 본문에서 뺀다
            elif parent and parent[1] == "table" and parent[2]["_ready"]:
                cell = {"row": 0, "col": 0, "rowspan": 1, "colspan": 1, "blocks": []}
                # LIST_HEADER: nparas(2) attr(4) unknown(2) col(2) row(2) colspan(2) rowspan(2)
                if len(payload) >= 16:
                    c, r, cs, rs = struct.unpack_from("<HHHH", payload, 8)
                    cell.update(col=c, row=r, colspan=cs, rowspan=rs)
                parent[2]["cells"].append(cell)
                ctx.stack.append((level, "cell", cell))
            elif parent and parent[1] == "table":
                ctx.stack.append((level, "caption", parent[2]))  # 표 캡션
            else:
                # 머리말/각주/글상자 등 기타 리스트: 내용은 본문 흐름에 그대로 둔다
                ctx.stack.append((level, "list", None))
    return ctx.root, ctx.skipped


def extract_hwp(path, with_skipped=False):
    ole = olefile.OleFileIO(path)
    try:
        header = ole.openstream("FileHeader").read()
        flags = struct.unpack_from("<I", header, 36)[0]
        compressed, encrypted, distribution = bool(flags & 1), bool(flags & 2), bool(flags & 4)
        if encrypted or distribution:
            raise ValueError(f"암호화/배포용 문서(flags={flags:#x})")
        sections = sorted(
            (e for e in ole.listdir() if e[0] == "BodyText"),
            key=lambda e: int(re.sub(r"\D", "", e[1]) or 0),
        )
        docinfo = ole.openstream("DocInfo").read()
        if compressed:
            docinfo = zlib.decompress(docinfo, -15)
        numbering = _Numbering(docinfo)  # 문단 번호는 구역이 바뀌어도 이어서 센다
        blocks, skipped = [], []
        for entry in sections:
            raw = ole.openstream(entry).read()
            if compressed:
                raw = zlib.decompress(raw, -15)
            b, sk = _parse_section(raw, numbering)
            blocks.extend(b)
            skipped.extend(sk)
        _strip_private(blocks)
        _strip_private(skipped)
        return (blocks, skipped) if with_skipped else blocks
    finally:
        ole.close()


def _strip_private(blocks):
    for b in blocks:
        prefix = b.pop("_prefix", "")
        if prefix and not b.get("text"):
            b["text"] = prefix.strip()  # 글자 없는 번호 문단(서식의 빈 칸 "1. 2. 3.")도 한글처럼 번호를 남긴다
        if b["type"] == "table":
            b.pop("_ready", None)
            _strip_private(b.get("caption", []))
            for c in b["cells"]:
                _strip_private(c["blocks"])


# ---------------------------------------------------------------- HWPX

_HP = "http://www.hancom.co.kr/hwpml/2011/paragraph"


def _q(tag):
    return f"{{{_HP}}}{tag}"


def _hwpx_t_text(t):
    """<hp:t> 내부의 텍스트(줄바꿈·탭 포함)."""
    parts = [t.text or ""]
    for c in t:
        if c.tag == _q("lineBreak"):
            parts.append("\n")
        elif c.tag == _q("tab"):
            parts.append("\t")
        parts.append(c.tail or "")
    return "".join(parts)


def _hwpx_blocks(container, skipped=None):
    """container(subList 등) 직계 문단을 순회하며 블록 생성.

    skipped: 본문에 넣지 않는 개체(머리말·꼬리말·글상자 등 ctrl)의 글자를 검증용으로 모을 목록
    """
    blocks = []
    for p in container.findall(_q("p")):
        # 문단 텍스트(표 내부 텍스트 제외)
        text_parts = []
        tables = []
        for run in p.findall(_q("run")):
            for child in run:
                if child.tag == _q("t"):
                    text_parts.append(_hwpx_t_text(child))
                elif child.tag == _q("tab"):
                    text_parts.append("\t")
                elif child.tag == _q("tbl"):
                    tables.append(child)
                elif skipped is not None:
                    txt = "".join(child.itertext())
                    if txt.strip():
                        skipped.append({"type": "p", "text": txt})
        blocks.append({"type": "p", "text": "".join(text_parts)})
        for tbl in tables:
            blocks.append(_hwpx_table(tbl, skipped))
    return blocks


def _hwpx_table(tbl, skipped=None):
    out = {"type": "table", "rows": int(tbl.get("rowCnt", 0)), "cols": int(tbl.get("colCnt", 0)), "cells": []}
    cap = tbl.find(_q("caption"))
    if cap is not None and cap.find(_q("subList")) is not None:
        caption = _hwpx_blocks(cap.find(_q("subList")), skipped)
        if any(b.get("text", "").strip() or b["type"] == "table" for b in caption):
            out["caption"] = caption  # 표 제목(캡션)
    for tc in tbl.iter(_q("tc")):
        if tc.getparent().getparent() is not tbl:
            continue  # 중첩 표의 셀은 재귀로 처리
        addr, span = tc.find(_q("cellAddr")), tc.find(_q("cellSpan"))
        sub = tc.find(_q("subList"))
        out["cells"].append({
            "row": int(addr.get("rowAddr", 0)) if addr is not None else 0,
            "col": int(addr.get("colAddr", 0)) if addr is not None else 0,
            "rowspan": int(span.get("rowSpan", 1)) if span is not None else 1,
            "colspan": int(span.get("colSpan", 1)) if span is not None else 1,
            "blocks": _hwpx_blocks(sub, skipped) if sub is not None else [],
        })
    return out


def extract_hwpx(path, with_skipped=False):
    with zipfile.ZipFile(path) as z:
        names = sorted(
            (n for n in z.namelist() if re.match(r"Contents/section\d+\.xml$", n)),
            key=lambda n: int(re.sub(r"\D", "", n)),
        )
        blocks, skipped = [], []
        for n in names:
            root = etree.fromstring(z.read(n))
            blocks.extend(_hwpx_blocks(root, skipped))
        return (blocks, skipped) if with_skipped else blocks


def extract(path, with_skipped=False):
    """with_skipped=True면 (블록, 본문에서 버린 내용) 튜플을 돌려준다(검증용)."""
    with open(path, "rb") as f:
        magic = f.read(8)
    if magic.startswith(b"\xd0\xcf\x11\xe0"):
        return extract_hwp(path, with_skipped)
    if magic.startswith(b"PK"):
        return extract_hwpx(path, with_skipped)
    if magic.startswith(b"HWP Docu"):
        raise ValueError("HWP 3.x 구형 포맷(변환 필요)")
    raise ValueError(f"알 수 없는 형식: {magic!r}")


def table_to_grid(tbl):
    """표를 2차원 텍스트 그리드로 변환(병합 셀은 좌상단에만 텍스트)."""
    rows = max([tbl["rows"]] + [c["row"] + c["rowspan"] for c in tbl["cells"]] or [0])
    cols = max([tbl["cols"]] + [c["col"] + c["colspan"] for c in tbl["cells"]] or [0])
    grid = [["" for _ in range(cols)] for _ in range(rows)]
    for c in tbl["cells"]:
        if c["row"] < rows and c["col"] < cols:
            grid[c["row"]][c["col"]] = flatten_text(c["blocks"])
    return grid


def flatten_text(blocks, sep="\n"):
    out = []
    for b in blocks:
        if b["type"] == "p":
            out.append(b["text"])
        else:
            if b.get("caption"):
                out.append(flatten_text(b["caption"], sep))
            for c in b["cells"]:
                out.append(flatten_text(c["blocks"], sep))
    return sep.join(out)
