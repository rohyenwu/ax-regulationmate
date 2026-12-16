"""규정 버전 하나(파싱 JSON 1개)를 Neo4j에 넣는다. 설계: docs/그래프설계_2026-11-18.md

사용: python graph/load.py <reg_id> [...]   예: python graph/load.py 101763
 - 규정 하나의 모든 버전(data/parsed/<reg_id>_전문_*.json)을 지우고 날짜순으로 다시 넣는다.
 - 버전끼리 AMENDED_TO로 잇고, 마지막 버전만 현행(is_current)으로 표시한다. 폐지 규정은 현행 없음.
 - REFERS_TO(참조)는 다음 단계.
"""
import collections
import csv
import datetime
import json
import os
import re
import sys
from pathlib import Path

from dotenv import load_dotenv
from neo4j import GraphDatabase

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "parser"))
from split import table_to_html, table_to_text  # noqa: E402

# 파서 단위 → 그래프 라벨
LABEL = {"조": "Article", "항": "Paragraph", "호": "Item", "목": "SubItem", "세목": "SubSubItem"}
ALL_LABELS = ["Regulation", "Article", "Paragraph", "Item", "SubItem", "SubSubItem",
              "Addendum", "AddendumArticle", "AppendixTable", "AppendixForm"]
RE_AMEND = re.compile(r"[<〈\[［]\s*(?:본조신설|전문개정|개정|신설|삭제|종전)[^>〉\]］]*[>〉\]］]")
RE_FILE = re.compile(r"^(\d+)_전문_(\d{4}-\d{2}-\d{2})_")
PARSER_MARK = ("원문에 ① 표시 없음", "원문 번호 이상")  # 파서 확인용 표시는 그래프에 안 넣는다


def clean_title(t):
    """장·절 이름: 글자마다 띄운 것("총  칙", "교 육 과 정")만 붙이고, 나머지는 띄어쓰기 1칸으로"""
    words = (t or "").split()
    return "".join(words) if words and all(len(w) == 1 for w in words) else " ".join(words)


def valid_date(s):
    """원문 날짜가 틀린 경우(2월 30일 등)는 None"""
    try:
        return datetime.date.fromisoformat(s).isoformat() if s else None
    except ValueError:
        return None


class Builder:
    """JSON 트리 → nodes[(label, props)], edges[(parent_id, child_id, order)]"""

    def __init__(self, reg_id, date, current):
        self.common = {"reg_id": reg_id, "effective_date": date, "is_current": current}
        self.base = f"{reg_id}@{date}"
        self.nodes, self.edges, self.ids = [], [], {}  # ids: id → 라벨

    def add(self, label, nid, props, parent=None, order=None):
        if nid in self.ids:  # 원문 번호 중복(예: 같은 호 번호 두 번) → 뒤에 #2, #3
            k = 2
            while f"{nid}#{k}" in self.ids:
                k += 1
            nid = f"{nid}#{k}"
        self.ids[nid] = label
        self.nodes.append((label, {"id": nid, **self.common, **props}))
        if parent:
            self.edges.append((parent, nid, order))
        return nid

    @staticmethod
    def unit_props(u):
        """조·항·호·목 공통: 번호, 본문, 개정 표시, 표, 표 주석"""
        p = {"num": None if u["num"] is None else str(u["num"]), "text": u["text"]}
        notes = [n for n in u["notes"] if isinstance(n, str)]
        amend = [n for n in notes if RE_AMEND.fullmatch(n.strip())] + RE_AMEND.findall(u["text"])
        other = [n for n in notes if not RE_AMEND.fullmatch(n.strip()) and not n.startswith(PARSER_MARK)]
        tables = [n["table"] for n in u["notes"] if isinstance(n, dict)]
        if amend:
            p["amendment_notes"] = amend
        if other:
            p["notes"] = other
        if tables:
            p["table_html"] = "\n".join(table_to_html(t) for t in tables)
            p["table_text"] = "\n\n".join(table_to_text(t) for t in tables)
        return p

    def units(self, units, parent_id, parent_path, chapter, article_label="Article"):
        """본문 트리. 장·절은 노드로 만들지 않고 chapter_path로 내린다."""
        order = 0
        for u in units:
            if u["unit"] in ("장", "절", "관"):
                name = f"제{u['num']}{u['unit']} {clean_title(u.get('title'))}".strip()
                self.units(u["children"], parent_id, parent_path, chapter + [name], article_label)
                continue
            order += 1
            label = article_label if u["unit"] == "조" else LABEL[u["unit"]]
            path = f"{parent_path}/{u['unit']}{u['num']}"
            props = self.unit_props(u)
            if u["unit"] == "조":
                props["title"] = u.get("title")
                props["is_deleted"] = u.get("status") == "삭제"
                if article_label == "Article":
                    props["chapter_path"] = " > ".join(chapter)
            nid = self.add(label, path, props, parent_id, order)
            self.units(u["children"], nid, nid, chapter, article_label)

    def build(self, doc, name=None, header_only=False):
        reg = self.add("Regulation", self.base, {
            "name": name or doc["title"], "status": "current" if self.common["is_current"] else "amended"})
        if header_only:  # 폐지 문장만 있는 폐지 문서: 규정 노드만
            return
        self.units(doc["body"], reg, self.base, [])
        order = sum(1 for p, _, _ in self.edges if p == reg)  # 본문 다음 순서부터
        for i, a in enumerate(doc["addenda"], 1):
            order += 1
            sentences = [u["text"] for u in a["units"] if u["unit"] == "문장"]
            aid = self.add("Addendum", f"{self.base}/부칙{i}", {
                "header": a["header"], "kind": a["kind"],
                "date": valid_date(a["date"]), "text": "\n".join(sentences)}, reg, order)
            self.units([u for u in a["units"] if u["unit"] != "문장"], aid, aid, [], "AddendumArticle")
        for a in doc["appendices"]:
            order += 1
            num = a["num"] or ""
            if a["kind"] == "별표":
                props = {"num": a["num"], "title": a["title"], "related": a["related"]}
                if a["tables"]:
                    props["table_html"] = "\n".join(t["html"] for t in a["tables"])
                    props["table_text"] = "\n\n".join(t["text"] for t in a["tables"])
                if a["lines"]:
                    props["text"] = "\n".join(a["lines"])
                self.add("AppendixTable", f"{self.base}/별표{num}", props, reg, order)
            else:
                self.add("AppendixForm", f"{self.base}/별지{num}",
                         {"num": a["num"], "title": a["title"]}, reg, order)


def ensure_schema(driver):
    for label in ALL_LABELS:
        driver.execute_query(
            f"CREATE CONSTRAINT {label.lower()}_id IF NOT EXISTS FOR (n:{label}) REQUIRE n.id IS UNIQUE")
        driver.execute_query(f"CREATE INDEX {label.lower()}_reg IF NOT EXISTS FOR (n:{label}) ON (n.reg_id)")
    driver.execute_query("CREATE INDEX article_reg_num IF NOT EXISTS FOR (n:Article) ON (n.reg_id, n.num)")


# ---------------------------------------------------------------- 버전 계획
ROOT = Path(__file__).resolve().parent.parent
PARSED = ROOT / "data" / "parsed"
RAW = ROOT / "data" / "AX_규정집_2026-10-08" / "raw"
REPEAL_DIR = "09_폐지규정"
RE_FILE_FULL = re.compile(r"^(\d+)_전문_(\d{4}-\d{2}-\d{2})_(\d+)_")


def raw_folders():
    return {p.stem: p.parent.name for p in RAW.glob("*/*")}


INDEX = RAW.parent / "index.json"  # 규정집 홈페이지 게시판 목록 (분류·관리부서·작성일)


def board_meta():
    """게시판 글 번호 → {category, department, promulgated}"""
    if not INDEX.exists():
        return {}
    return {str(it["article_no"]): {"category": it.get("category") or None, "department": it.get("dept") or None,
                                    "promulgated": (it.get("promulgated") or "").replace(".", "-")}
            for it in json.loads(INDEX.read_text(encoding="utf-8"))}


def regulation_meta(group, boards):
    """규정의 분류·관리부서: 홈페이지 값 그대로. 게시글이 여럿이면 가장 최근 글 것."""
    posts = [boards[b] for b in group["members"] if b in boards]
    if not posts:
        return {"category": None, "department": None}
    p = max(posts, key=lambda p: p["promulgated"])
    return {"category": p["category"], "department": p["department"]}


RE_NAME_TAIL = re.compile(r"\([^)]*[~차년][^)]*\)")  # (~93차개정), (2025~) 같은 꼬리


def norm_name(name):
    """같은 규정인지 비교용: 꼬리 괄호, '국립', 학교 이름, 띄어쓰기·밑줄 제거"""
    n = RE_NAME_TAIL.sub("", name)
    n = re.sub(r"^(국립)?금오공과대학교", "", n)
    return re.sub(r"[\s_·・ㆍ]", "", n)


def display_name(name):
    """그래프에 넣을 규정 이름: 꼬리 괄호 빼고 밑줄을 띄어쓰기로"""
    return re.sub(r"\s+", " ", RE_NAME_TAIL.sub("", name).replace("_", " ")).strip()


REGISTRY = ROOT / "data" / "regulations.csv"  # 규정 ID 원본: 규정 하나 = ID 하나, 한 번 붙이면 안 바뀜


def regulation_groups():
    """규정 목록. 반환 {규정 ID: {"members": [게시판 글 번호…], "name": 이름}}

    - 규정 ID는 우리가 1번부터 붙인 번호. data/regulations.csv에 저장하고, 이미 있는 규정은 그 ID를 그대로 쓴다.
    - 새 규정(처음 보는 게시판 글)은 마지막 ID 다음 번호를 받는다.
    - 게시판에 글이 나뉘어 올라간 같은 규정(학칙 등)은 이름이 같으면 하나로 합친다.
      (옛 데이터를 처음 넣을 때 쓰는 규칙. 나중에 플랫폼으로 오는 개정안은 사람이 규정을 골라서 올린다.)
    """
    files = collections.defaultdict(list)  # 글 번호 → [(날짜, 파일 이름)]
    for p in PARSED.glob("*_전문_*.json"):
        m = re.match(r"^(\d+)_전문_(\d{4}-\d{2}-\d{2})_\d+_(.*)$", p.stem)
        files[m.group(1)].append((m.group(2), m.group(3)))
    by_name = collections.defaultdict(list)
    for board_id, fs in files.items():
        by_name[norm_name(fs[0][1])].append(board_id)

    # 저장된 목록 읽기
    groups, owner = {}, {}
    if REGISTRY.exists():
        for r in csv.DictReader(open(REGISTRY, encoding="utf-8-sig")):
            members = r["board_ids"].split(";")
            groups[r["reg_id"]] = {"members": members, "name": r["name"]}
            owner.update({b: r["reg_id"] for b in members})

    next_id = max(map(int, groups), default=0) + 1
    for key in sorted(by_name):  # 처음 만들 때는 이름 가나다순으로 1번부터
        ids = sorted(by_name[key], key=lambda b: min((d for d, _ in files[b] if d != "0000-00-00"),
                                                     default="9999"))
        known = {owner[b] for b in ids if b in owner}
        if len(known) > 1:
            raise ValueError(f"이름이 같은 게시판 글 {ids}이 서로 다른 규정 ID {known}에 있음: 목록 확인 필요")
        if known:
            rid = known.pop()
        else:
            rid, next_id = str(next_id), next_id + 1
        g = groups.setdefault(rid, {"members": [], "name": None})
        g["members"] += [b for b in ids if b not in g["members"]]
        if g["name"] is None:
            newest = max(ids, key=lambda b: max(d for d, _ in files[b]))
            g["name"] = display_name(files[newest][0][1])
    return groups


def save_registry(groups):
    with open(REGISTRY, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["reg_id", "name", "board_ids"])
        for rid in sorted(groups, key=int):
            w.writerow([rid, groups[rid]["name"], ";".join(groups[rid]["members"])])


def version_date(doc, hist, site_date):
    """버전 날짜 = 개정일: 맨 위 제·개정 이력의 마지막 날짜(폐지 줄 제외).
    이력이 없으면 부칙 머리의 날짜, 그것도 없으면 규정집 홈페이지 첨부파일 날짜(파일명)."""
    amend = [h["date"] for h in hist if "폐지" not in h["kind"]]
    if amend:
        return max(amend)
    add = [d for a in doc["addenda"] if (d := valid_date(a.get("date")))]
    if add:
        return max(add)
    return None if site_date == "0000-00-00" else site_date


def plan_regulation(group, folders):
    """규정 하나의 파일들 → 넣을 버전 목록과 폐지 정보.

    반환 {"versions": [(path, date, opts)], "repealed": bool, "repealed_date": str|None, "skipped": [(파일, 이유)]}
    - 버전 날짜는 개정일(version_date). 홈페이지 첨부파일 날짜는 이력·부칙에 날짜가 없을 때만 쓴다.
    - 폐지 문서(폐지규정 폴더 + 이력에 '폐지')는 새 버전으로 넣지 않고 폐지 표시로만 쓴다.
      다만 다른 버전이 하나도 없으면 폐지 문서에 붙은 옛 조문으로 트리를 만들고, 조문도 없으면 규정 노드만 만든다.
    """
    normal, repeal_docs, skipped = [], [], []
    in_repeal_dir = False
    paths = sorted(p for b in group["members"] for p in PARSED.glob(f"{b}_전문_*.json"))
    for path in paths:
        m = RE_FILE_FULL.match(path.name)
        date, file_no = m.group(2), int(m.group(3))
        doc = json.loads(path.read_text(encoding="utf-8"))
        hist = [h for h in doc["history"] if valid_date(h["date"])]
        repeal_dates = [h["date"] for h in hist if "폐지" in h["kind"]]
        if folders.get(path.stem) == REPEAL_DIR:
            in_repeal_dir = True
        date = version_date(doc, hist, date)
        if date is None:
            skipped.append((path.name, "날짜 없음 (이력·부칙·파일명 모두)"))
            continue
        # 폐지 문서: 폐지규정 폴더에 있고, 이력에 '폐지'가 있거나 제목에 '폐지'가 있음(폐지 안건 "1. 폐지 사유")
        if folders.get(path.stem) == REPEAL_DIR and (repeal_dates or "폐지" in doc["title"]):
            repeal_dates = repeal_dates or [date]
            before = [h["date"] for h in hist if "폐지" not in h["kind"]]
            repeal_docs.append({"path": path, "doc": doc, "repealed_date": max(repeal_dates),
                                "before_date": max(before, default=None)})
        else:
            normal.append((date, file_no, path))

    # 같은 날짜 버전이 둘이면 파일 번호가 큰 쪽(나중에 올린 것)만
    by_date = {}
    for date, file_no, path in sorted(normal):
        if date in by_date:
            skipped.append((by_date[date][1].name, f"같은 날짜 {date} 중복, 파일 번호 큰 쪽 사용"))
        by_date[date] = (file_no, path)
    versions = [(path, date, {}) for date, (_, path) in sorted(by_date.items())]

    repealed = bool(repeal_docs) or in_repeal_dir
    repealed_date = max((r["repealed_date"] for r in repeal_docs), default=None)
    if not versions and repeal_docs:
        # 폐지 문서만 있음: 옛 조문이 가장 많이 붙은 문서를 쓴다
        r = max(repeal_docs, key=lambda r: len(r["doc"]["body"]))
        date = r["before_date"] or r["repealed_date"]
        versions = [(r["path"], date, {"header_only": not r["doc"]["body"]})]
    return {"versions": versions, "repealed": repealed, "repealed_date": repealed_date, "skipped": skipped}


def relink(driver, reg_id, repealed, repealed_date):
    """규정의 버전들을 날짜순으로 AMENDED_TO로 잇고 현행·개정됨·폐지 상태를 다시 맞춘다."""
    regs = driver.execute_query(
        "MATCH (r:Regulation {reg_id: $r}) RETURN r.id AS id ORDER BY r.effective_date", r=reg_id).records
    ids = [x["id"] for x in regs]
    driver.execute_query("MATCH (:Regulation {reg_id: $r})-[e:AMENDED_TO]->() DELETE e", r=reg_id)
    driver.execute_query(
        "UNWIND $pairs AS p MATCH (a:Regulation {id: p[0]}), (b:Regulation {id: p[1]}) "
        "CREATE (a)-[:AMENDED_TO {effective_date: b.effective_date}]->(b)",
        pairs=list(zip(ids, ids[1:])))
    last = ids[-1] if ids else None
    current = None if repealed else last
    driver.execute_query("MATCH (r:Regulation {reg_id: $r}) SET r.status = 'amended' REMOVE r.repealed_date",
                         r=reg_id)
    if last:
        driver.execute_query(
            "MATCH (r:Regulation {id: $id}) SET r.status = $s, r.repealed_date = date($d)",
            id=last, s="repealed" if repealed else "current", d=repealed_date)
    for label in ALL_LABELS:
        driver.execute_query(
            f"MATCH (n:{label} {{reg_id: $r}}) "
            "SET n.is_current = ($cur IS NOT NULL AND (n.id = $cur OR n.id STARTS WITH $cur + '/'))",
            r=reg_id, cur=current)
    return ids


def load_regulation(driver, reg_id, group, folders, boards=None):
    """규정 하나(묶음)의 모든 버전을 지우고 다시 넣은 뒤 버전을 잇는다."""
    plan = plan_regulation(group, folders)
    meta = regulation_meta(group, board_meta() if boards is None else boards)
    for label in ALL_LABELS:
        driver.execute_query(f"MATCH (n:{label} {{reg_id: $r}}) DETACH DELETE n", r=reg_id)
    for path, date, opts in plan["versions"]:
        load_file(driver, path, reg_id=reg_id, date=date, name=group["name"], meta=meta, **opts)
    ids = relink(driver, reg_id, plan["repealed"], plan["repealed_date"])
    return plan, ids


def load_file(driver, path, reg_id=None, date=None, current=False, name=None, header_only=False, meta=None):
    m = RE_FILE.match(Path(path).name)
    board_id = m.group(1)
    reg_id, date = reg_id or board_id, date or m.group(2)
    doc = json.loads(Path(path).read_text(encoding="utf-8"))
    return load_doc(driver, doc, reg_id, date, current=current, name=name, header_only=header_only,
                    board_id=board_id, meta=meta)


def load_doc(driver, doc, reg_id, date, current=False, name=None, header_only=False, board_id=None, meta=None):
    """파서 결과 모양 dict 하나를 버전 하나로 넣는다 (파일에서 왔든 규정 플랫폼에서 왔든).
    meta = {"category": 분류, "department": 관리부서} → 규정(버전) 노드 속성. 값이 None이면 안 넣음."""
    b = Builder(reg_id, date, current)
    b.build(doc, name=name, header_only=header_only)
    if board_id:
        b.nodes[0][1]["board_id"] = board_id  # 규정 노드에 원래 게시판 글 번호
    for k, v in (meta or {}).items():
        if v is not None:
            b.nodes[0][1][k] = v
    # 같은 버전이 있으면 지우고 다시 넣는다 (id가 "reg_id@개정일"로 시작)
    for label in ALL_LABELS:
        driver.execute_query(f"MATCH (n:{label}) WHERE n.id STARTS WITH $p DETACH DELETE n",
                             p=b.base + "/")
    driver.execute_query("MATCH (n:Regulation {id: $id}) DETACH DELETE n", id=b.base)

    by_label = {}
    for label, props in b.nodes:
        by_label.setdefault(label, []).append(props)
    for label, rows in by_label.items():
        driver.execute_query(
            f"UNWIND $rows AS row CREATE (n:{label}) SET n = row, n.effective_date = date(row.effective_date) "
            "WITH n, row WHERE row.date IS NOT NULL SET n.date = date(row.date)",
            rows=rows)
    # 간선은 (부모 라벨, 자식 라벨) 묶음마다 넣어야 id 인덱스를 쓴다
    by_pair = {}
    for p, c, o in b.edges:
        by_pair.setdefault((b.ids[p], b.ids[c]), []).append({"p": p, "c": c, "o": o})
    for (pl, cl), rows in by_pair.items():
        driver.execute_query(
            f"UNWIND $rows AS row MATCH (p:{pl} {{id: row.p}}), (c:{cl} {{id: row.c}}) "
            "CREATE (p)-[:CONTAINS {order: row.o}]->(c)", rows=rows)
    return reg_id, date, b


def connect():
    load_dotenv()
    return GraphDatabase.driver(os.environ["NEO4J_URI"],
                                auth=(os.environ["NEO4J_USER"], os.environ["NEO4J_PASSWORD"]))


if __name__ == "__main__":
    # 사용: python graph/load.py <규정 ID> [...]          예: python graph/load.py 3 15
    #       python graph/load.py board <게시판 글 번호>     예: python graph/load.py board 101763
    groups = regulation_groups()
    save_registry(groups)
    owner = {b: rid for rid, g in groups.items() for b in g["members"]}
    #       python graph/load.py all                         (전체)
    args = sys.argv[1:]
    if args[:1] == ["all"]:
        reg_ids = sorted(groups, key=int)
    elif args[:1] == ["board"]:
        reg_ids = [owner[a] for a in args[1:]]
    else:
        reg_ids = args
    with connect() as driver:
        ensure_schema(driver)
        folders, boards = raw_folders(), board_meta()
        for n, reg_id in enumerate(reg_ids, 1):
            plan, ids = load_regulation(driver, reg_id, groups[reg_id], folders, boards)
            print(f"[{n}/{len(reg_ids)}] {groups[reg_id]['name']} (규정 ID {reg_id}, 게시판 글 {groups[reg_id]['members']})",
                  flush=True)
            state = f"폐지({plan['repealed_date'] or '날짜 모름'})" if plan["repealed"] else "현행 있음"
            print(f"{reg_id}: 버전 {len(ids)}개 {[i.split('@')[1] for i in ids]} → {state}")
            for f, why in plan["skipped"]:
                print(f"   뺀 파일: {f[:60]} ({why})")
