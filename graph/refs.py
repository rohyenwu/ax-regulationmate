"""조문 안의 인용을 찾아 REFERS_TO 화살표로 잇는다. 설계: docs/그래프설계_2026-11-18.md "참조 화살표 규칙"

사용: python graph/refs.py all      (전체 버전의 REFERS_TO를 지우고 다시 만든다)

규칙
 - 같은 규정 인용("제2조제1호")은 같은 판 안에서 잇는다.
 - 다른 규정 인용("「학칙」 제5조")은
     현행(그 규정의 마지막 판)의 화살표 → 상대 규정의 마지막 판
     옛 판의 화살표                    → 그 판이 현행에서 내려온 날(다음 판 개정일) 기준 상대 규정의 판
     시점을 적은 정적 인용("구 「…」", "개정되기 전의 것") → 인용한 판의 개정일 기준 판에 고정(is_fixed)
 - 원문이 가리킨 노드 하나로 잇는다(호를 가리키면 호). 그 노드가 없으면 있는 데까지 올라가서 잇고 partial 표시,
   조도 없거나 가리킨 노드가 '삭제 <날짜>' 표시로만 남아 있으면 그 내용이 마지막으로 있던 옛 판의 노드로 잇고
   is_gone 표시(2026-11-19 결정),
   어느 판에도 없으면 화살표 대신 인용한 노드의 unresolved_refs에 원문 표현을 남긴다.
 - 학교 밖 법령(「고등교육법」 등)은 잇지 않는다.
 - 별표·별지 인용("별표 3", "별지 제2호 서식")은 같은 판의 별표·별지로, 별표의 "관련 조"는 별표 → 조로 잇는다.
"""
import collections
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from load import ALL_LABELS, connect, norm_name, regulation_groups  # noqa: E402

SOURCE_LABELS = ["Article", "Paragraph", "Item", "SubItem", "SubSubItem"]

# 인용 하나: 제5조의2제1항제3호가목 (뒤쪽은 생략 가능)
RE_FULL = r"제\s*(?P<jo>\d+)\s*조(?:\s*의\s*(?P<jo2>\d+))?(?:\s*제\s*(?P<hang>\d+)\s*항)?(?:\s*제\s*(?P<ho>\d+)\s*호(?:\s*의\s*(?P<ho2>\d+))?)?(?:\s*(?P<mok>[가-하])\s*목)?"
RE_SAMEJO = r"(?:같은|동|이)\s*조\s*제\s*(?P<sj_hang>\d+)\s*항(?:\s*제\s*(?P<sj_ho>\d+)\s*호)?(?:\s*(?P<sj_mok>[가-하])\s*목)?"
RE_HANG = r"제\s*(?P<b_hang>\d+)\s*항(?:\s*제\s*(?P<b_ho>\d+)\s*호)?(?:\s*(?P<b_mok>[가-하])\s*목)?"
RE_HO = r"(?:같은\s*항\s*)?제\s*(?P<c_ho>\d+)\s*호(?:\s*(?P<c_mok>[가-하])\s*목)?"
RE_QUOTE = r"(?P<old>구\s*|종전의\s*)?[「『｢](?P<name>[^」』｣]{1,80})[」』｣]"
RE_APP = r"별\s*표\s*(?P<pyo>\d+(?:\s*의\s*\d+)?)|별\s*지\s*(?:서\s*식\s*)?제?\s*(?P<ji>\d+)\s*호(?:\s*의\s*(?P<ji2>\d+))?"
RE_ANY = re.compile("|".join(f"(?:{p})" for p in [RE_QUOTE, RE_APP, RE_FULL, RE_SAMEJO, RE_HANG, RE_HO]))
RE_CHAIN_GAP = re.compile(r"^[\s,·ㆍ및또는와과부터까지의에서내지~∼]*$")  # 인용끼리 이어지는 사이 글자
RE_OTHER_LAW = re.compile(r"(?<!이)(?<!이\s)(법|령|규칙|세칙|지침|요령|규정)\s*$")  # "규칙 제46조"처럼 이름 없는 다른 법령
# 「」 없이 쓴 규정 이름: "국립금오공과대학교 학칙 제73조", "학칙 제5조"
RE_BARE_NAME = re.compile(r"((?:국립)?금오공과대학교\s*[^「」,.;()\n]{0,40}?(?:학칙|규정|규칙|세칙|지침|요령|강령|정관)|(?<![가-힣])학칙)\s*$")
RE_SELF_WORD = re.compile(r"(?:이|같은|동)\s*(?:규정|학칙|강령|지침|규칙|세칙|요령|기준|정관)\s*$")
RE_STATIC = re.compile(r"개정되기\s*전의\s*것|\d{4}\s*[.년]\s*\d{1,2}\s*[.월]\s*\d{1,2}\s*일?\s*당시")
RE_BASIS = re.compile(r"^.{0,6}(근거|위임)")


def num_jo(m, p=""):
    return m.group(p + "jo") + (f"의{m.group(p + 'jo2')}" if m.group(p + "jo2") else "")


def parse_refs(text, own_jo, own_hang):
    """글 하나 → 인용 목록 [{reg: None(같은 규정)|이름, path: [(단위, 번호)…], raw, fixed, basis}]
    own_jo/own_hang: 인용한 노드가 속한 조·항 번호(“제2항”처럼 조 없이 쓴 인용을 풀 때 씀)"""
    out = []
    ctx_reg, ctx_old, ctx_jo, ctx_hang, prev_end = None, False, own_jo, own_hang, None

    def in_chain(start):
        if prev_end is None:
            return False
        gap = re.sub(r"\([^()]{0,60}\)", "", text[prev_end:start])  # (이하 "법"이라 한다), (… 개정되기 전의 것)
        return bool(RE_CHAIN_GAP.match(gap)) and len(gap) <= 8

    for m in RE_ANY.finditer(text):
        g = m.groupdict()
        before = text[max(0, m.start() - 12):m.start()]
        before_long = text[max(0, m.start() - 60):m.start()]
        after = text[m.end():m.end() + 30]
        if g["name"]:  # 「규정 이름」
            ctx_reg, ctx_old = g["name"].strip(), bool(g["old"]) or bool(RE_STATIC.search(after))
            ctx_jo = ctx_hang = None
            out.append({"reg": ctx_reg, "path": [], "raw": m.group(0), "fixed": ctx_old,
                        "basis": bool(RE_BASIS.search(after)), "whole": True})
            prev_end = m.end()
            continue
        chained = in_chain(m.start())
        if not chained:
            bare = RE_BARE_NAME.search(before_long)
            if RE_SELF_WORD.search(before):
                ctx_reg, ctx_old = None, False
            elif bare:
                ctx_reg, ctx_old = bare.group(1).strip(), False
            elif RE_OTHER_LAW.search(before):
                ctx_reg, ctx_old = "?", False  # 이름 모를 다른 법령: 건너뜀
            else:
                ctx_reg, ctx_old = None, False
            ctx_jo, ctx_hang = (own_jo, own_hang) if ctx_reg is None else (None, None)
        if out and chained and out[-1].get("whole") and out[-1]["reg"] == ctx_reg:
            out.pop()  # 「A」 바로 뒤에 조가 오면 규정 전체 인용이 아니라 그 조 인용
        if g["pyo"] or g["ji"]:
            if ctx_reg is not None:
                prev_end = m.end()
                continue  # 다른 규정의 별표는 잇지 않는다
            path = [("별표", re.sub(r"\s+", "", g["pyo"]))] if g["pyo"] else \
                [("별지", g["ji"] + (f"의{g['ji2']}" if g["ji2"] else ""))]
        elif g["jo"]:
            ctx_jo, ctx_hang = num_jo(m), g["hang"]
            path = [("조", ctx_jo)]
            if g["hang"]:
                path.append(("항", g["hang"]))
            if g["ho"]:
                path.append(("호", g["ho"] + (f"의{g['ho2']}" if g["ho2"] else "")))
            if g["mok"]:
                path.append(("목", g["mok"]))
        elif g["sj_hang"] or g["b_hang"]:
            p = "sj_" if g["sj_hang"] else "b_"
            if ctx_jo is None:
                prev_end = m.end()
                continue
            ctx_hang = g[p + "hang"]
            path = [("조", ctx_jo), ("항", ctx_hang)]
            if g[p + "ho"]:
                path.append(("호", g[p + "ho"]))
            if g[p + "mok"]:
                path.append(("목", g[p + "mok"]))
        else:  # 제3호
            if ctx_jo is None:
                prev_end = m.end()
                continue
            path = [("조", ctx_jo)] + ([("항", ctx_hang)] if ctx_hang else []) + [("호", g["c_ho"])]
            if g["c_mok"]:
                path.append(("목", g["c_mok"]))
        prev_end = m.end()
        if ctx_reg == "?":
            continue
        out.append({"reg": ctx_reg, "path": path, "raw": m.group(0), "fixed": ctx_old,
                    "basis": bool(RE_BASIS.search(after)), "whole": False})
    return out


def own_position(node_id):
    """'7@2020-01-01/조5/항2/호1' → ('5', '2')"""
    jo = re.search(r"/조([^/#]+)", node_id)
    hang = re.search(r"/항([^/#]+)", node_id)
    return (jo.group(1) if jo else None), (hang.group(1) if hang else None)


RE_DELETED_REST = re.compile(r"제\s*\d+\s*조(?:\s*의\s*\d+)?|제목개정|전문개정|개정|삭제|[\d\s.,<>〈〉()\[\]]")


def is_deleted_text(text):
    """'삭제 <2026.4.28.>', '제12조 삭제<2020.1.1.>', '〈삭제〉<2002.3.26>' 처럼 삭제 표시만 있는 글인가"""
    text = re.sub(r"\s+", "", text)  # '<삭  제>'
    return "삭제" in text and not RE_DELETED_REST.sub("", text)


class Index:
    """그래프 전체의 노드 id·라벨, 규정별 버전 목록"""

    def __init__(self, driver):
        self.label = {}
        for label in ALL_LABELS:
            for r in driver.execute_query(f"MATCH (n:{label}) RETURN n.id AS id").records:
                self.label[r["id"]] = label
        self.versions = collections.defaultdict(list)  # reg_id → [(날짜, base, status, repealed_date)]
        for r in driver.execute_query(
                "MATCH (r:Regulation) RETURN r.reg_id AS reg, r.id AS id, toString(r.effective_date) AS d, "
                "r.status AS s, toString(r.repealed_date) AS rd ORDER BY d").records:
            self.versions[r["reg"]].append((r["d"], r["id"], r["s"], r["rd"]))
        groups = regulation_groups()
        self.by_name = {norm_name(g["name"]): rid for rid, g in groups.items()}
        # 그래프에 있는 규정 이름도 (규정 플랫폼에서 새로 만든 규정, 목록 파일이 없는 Docker)
        for r in driver.execute_query("MATCH (r:Regulation) RETURN DISTINCT r.reg_id AS rid, r.name AS name").records:
            self.by_name.setdefault(norm_name(r["name"]), r["rid"])
        # 글이 "삭제 <2026.4.28.>"뿐인 노드(번호만 남은 삭제 조항) → 없는 것으로 본다
        self.deleted = {r["id"] for r in driver.execute_query(
            "MATCH (n) WHERE n.text IS NOT NULL AND n.text CONTAINS '삭제' AND size(n.text) < 80 "
            "AND NOT (n)-[:CONTAINS]->() RETURN n.id AS id, n.text AS t").records if is_deleted_text(r["t"])}

    def reg_of_name(self, name):
        return self.by_name.get(norm_name(name))

    def end_date(self, reg_id, base):
        """이 판이 현행에서 내려온 날. 아직 마지막 판이면 None(폐지면 폐지일)"""
        vs = self.versions[reg_id]
        i = next(k for k, v in enumerate(vs) if v[1] == base)
        if i + 1 < len(vs):
            return vs[i + 1][0]
        return vs[i][3] if vs[i][2] == "repealed" and vs[i][3] not in (None, "None") else None

    def version_at(self, reg_id, date):
        """date 기준으로 시행 중이던 판(base). date가 None이면 마지막 판"""
        vs = [v for v in self.versions.get(reg_id, []) if date is None or v[0] <= date]
        return vs[-1][1] if vs else None

    def find(self, base, path):
        """원문이 가리킨 노드 id. 없으면 있는 데까지 올라감 → (id, partial) 또는 (None, None)"""
        if path and path[0][0] in ("별표", "별지"):
            nid = f"{base}/{path[0][0]}{path[0][1]}"
            return (nid, False) if nid in self.label else (None, None)
        tries = [path]
        if len(path) >= 2 and path[1] == ("항", "1"):  # ① 표시 없는 조: 제3조제1항제2호 → 조3/호2
            tries.append([path[0]] + path[2:])
        for p in tries:
            nid = base + "".join(f"/{u}{n}" for u, n in p)
            if nid in self.label and self.label[nid] in ("Article", "Paragraph", "Item", "SubItem", "SubSubItem") \
                    and nid not in self.deleted:
                return nid, False
        for k in range(len(path) - 1, 0, -1):
            nid = base + "".join(f"/{u}{n}" for u, n in path[:k])
            if nid in self.label and nid not in self.deleted:
                return nid, True
        return None, None

    def target_deleted(self, base, path):
        """원문이 가리킨 노드가 이 판에 '삭제' 표시로만 남아 있나"""
        if not path or path[0][0] in ("별표", "별지"):
            return False
        tries = [path] + ([[path[0]] + path[2:]] if len(path) >= 2 and path[1] == ("항", "1") else [])
        ids = [base + "".join(f"/{u}{n}" for u, n in p) for p in tries]
        return any(i in self.deleted for i in ids) and not any(i in self.label and i not in self.deleted for i in ids)

    def find_gone(self, reg_id, base, path):
        """base 판에 그 조가 없을 때: base보다 앞선 판 중 그 노드가 마지막으로 있던 판의 노드 id (없으면 None)"""
        vs = self.versions[reg_id]
        i = next(k for k, v in enumerate(vs) if v[1] == base)
        for _, old_base, _, _ in reversed(vs[:i]):
            nid, partial = self.find(old_base, path)
            if nid is not None and not partial:
                return nid
        return None


def resolve_version(idx, src_reg, src_base, src_date, tgt_reg, fixed):
    if tgt_reg == src_reg:
        return src_base
    if fixed:
        return idx.version_at(tgt_reg, src_date)
    return idx.version_at(tgt_reg, idx.end_date(src_reg, src_base))


def build_refs(idx, rows):
    """rows: [(id, label, reg_id, base, date, text)] → edges[(src, tgt, props)], unresolved{src: [raw]}"""
    edges, unresolved, seen = [], collections.defaultdict(list), set()
    stats = collections.Counter()
    for nid, reg, base, date, text in rows:
        if is_deleted_text(text):  # '제56조 삭제 <…>'의 '제56조'는 인용이 아님
            continue
        jo, hang = own_position(nid)
        for ref in parse_refs(text, jo, hang):
            if ref["reg"] is None:
                tgt_reg = reg
            else:
                tgt_reg = idx.reg_of_name(ref["reg"])
                if tgt_reg is None:
                    stats["학교 밖 법령(건너뜀)"] += 1
                    continue
            tbase = resolve_version(idx, reg, base, date, tgt_reg, ref["fixed"])
            if tbase is None:
                unresolved[nid].append(ref["raw"])
                stats["그 시점에 없던 규정"] += 1
                continue
            gone = False
            if ref["whole"]:
                tid, partial = tbase, False
            elif idx.target_deleted(tbase, ref["path"]):  # 가리킨 항이 '삭제'로만 남음 → 옛 판으로
                tid, partial = idx.find_gone(tgt_reg, tbase, ref["path"]), False
                gone = tid is not None
                if tid is None:
                    tid, partial = idx.find(tbase, ref["path"])
            else:
                tid, partial = idx.find(tbase, ref["path"])
                if tid is None:  # 그 판에 조가 없음 → 마지막으로 있던 옛 판으로 (is_gone 표시)
                    tid, partial = idx.find_gone(tgt_reg, tbase, ref["path"]), False
                    gone = tid is not None
            if tid is None:
                unresolved[nid].append(ref["raw"])
                stats["못 찾음"] += 1
                continue
            if tid == nid or (nid, tid) in seen:
                continue
            seen.add((nid, tid))
            stats["같은 규정" if tgt_reg == reg else "다른 규정"] += 1
            stats["partial"] += partial
            stats["fixed"] += ref["fixed"]
            stats["is_gone(옛 판으로)"] += gone
            edges.append((nid, tid, {"raw": ref["raw"], "is_basis": ref["basis"],
                                     "is_fixed": ref["fixed"], "partial": partial, "is_gone": gone}))
    return edges, unresolved, stats


def write_edges(driver, idx, edges):
    by_pair = collections.defaultdict(list)
    for s, t, p in edges:
        by_pair[(idx.label[s], idx.label[t])].append({"s": s, "t": t, **p})
    for (sl, tl), rows in by_pair.items():
        for i in range(0, len(rows), 5000):
            driver.execute_query(
                f"UNWIND $rows AS row MATCH (s:{sl} {{id: row.s}}), (t:{tl} {{id: row.t}}) "
                "CREATE (s)-[:REFERS_TO {raw: row.raw, is_basis: row.is_basis, is_fixed: row.is_fixed, "
                "partial: row.partial, is_gone: row.is_gone}]->(t)", rows=rows[i:i + 5000])


def write_unresolved(driver, idx, unresolved):
    by_label = collections.defaultdict(list)
    for nid, raws in unresolved.items():
        by_label[idx.label[nid]].append({"id": nid, "u": raws})
    for label, rows in by_label.items():
        driver.execute_query(f"UNWIND $rows AS row MATCH (n:{label} {{id: row.id}}) SET n.unresolved_refs = row.u",
                             rows=rows)


def source_rows(driver, where="", **params):
    """인용을 찾을 노드: 본문의 조·항·호·목 (부칙 안은 다른 규정 개정 지시문이 많아 뺀다)"""
    rows = []
    for label in SOURCE_LABELS:
        rows += [(r["id"], r["reg"], r["id"].split("/")[0], r["d"], r["t"]) for r in driver.execute_query(
            f"MATCH (n:{label}) WHERE n.text IS NOT NULL AND NOT n.id CONTAINS '/부칙' {where} "
            "RETURN n.id AS id, n.reg_id AS reg, toString(n.effective_date) AS d, n.text AS t", **params).records]
    return rows


def appendix_rows(driver, where="", **params):
    """별표의 '관련 조'(제15조 및 제22조) → 별표에서 조로"""
    return [(r["id"], r["reg"], r["id"].split("/")[0], r["d"], r["rel"]) for r in driver.execute_query(
        f"MATCH (n:AppendixTable) WHERE n.related IS NOT NULL {where} "
        "RETURN n.id AS id, n.reg_id AS reg, toString(n.effective_date) AS d, n.related AS rel", **params).records]


def link_all(driver):
    idx = Index(driver)
    driver.execute_query("MATCH ()-[e:REFERS_TO]->() DELETE e")
    for label in SOURCE_LABELS:
        driver.execute_query(f"MATCH (n:{label}) WHERE n.unresolved_refs IS NOT NULL REMOVE n.unresolved_refs")
    edges, unresolved, stats = build_refs(idx, source_rows(driver) + appendix_rows(driver))
    write_edges(driver, idx, edges)
    write_unresolved(driver, idx, unresolved)
    return len(edges), stats


if __name__ == "__main__":
    if sys.argv[1:] == ["all"]:
        with connect() as driver:
            n, stats = link_all(driver)
            print(f"REFERS_TO {n}개", dict(stats))
