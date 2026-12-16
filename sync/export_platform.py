"""규정 플랫폼에 줄 기존 데이터 만들기 (처음 DB 채우기용).

사용: python sync/export_platform.py <출력 폴더>

만드는 것
  <출력>/versions/<버전 ID>.json   버전마다 B안 JSON 하나 (+ category, department)
  <출력>/regulations.json          규정 목록: ID, 이름, 분류, 관리부서, 현행·폐지, 버전 목록
  <출력>/versions.json             버전 목록: 버전 ID, 개정일, 홈페이지 날짜, 상태, 원본 파일
버전 날짜는 graph/load.py와 같은 규칙(개정일 = 제·개정 이력의 마지막 날짜)이라 그래프의 버전 ID와 같다.
분류·관리부서는 규정집 홈페이지 값 그대로 (규정 하나에 게시글이 여럿이면 가장 최근 글).
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "graph"))
sys.path.insert(0, str(ROOT / "parser"))
sys.path.insert(0, str(ROOT))
from load import (PARSER_MARK, RE_FILE_FULL, board_meta, plan_regulation, raw_folders,  # noqa: E402
                  regulation_groups, regulation_meta, valid_date)
from split import table_to_html  # noqa: E402

from sync.convert import validate  # noqa: E402

EXTRACTED = ROOT / "data" / "extracted" / "blocks"


def node(u):
    """파서 단위 → B안 노드. 따로 떨어진 줄(<본조신설 …>, 표 주석)은 원문처럼 text 뒤에 줄을 바꿔 붙인다."""
    extra = [n for n in u.get("notes") or [] if isinstance(n, str) and not n.startswith(PARSER_MARK)]
    tables = [n["table"] for n in u.get("notes") or [] if isinstance(n, dict)]
    out = {"unit": u["unit"]}
    if u.get("num") is not None:
        out["num"] = str(u["num"])
    if u.get("title") is not None:
        out["title"] = u["title"]
    out["text"] = "\n".join([u.get("text") or ""] + extra).strip("\n")
    out["deleted"] = u.get("status") == "삭제"
    if tables:
        out["table_html"] = "".join(table_to_html(t) for t in tables)
    out["children"] = [node(c) for c in u.get("children") or []]
    return out


def to_b(doc, reg_id, name, date, meta):
    return {
        "reg_id": reg_id, "name": name, "effective_date": date,
        "category": meta["category"], "department": meta["department"],
        "history": [{"kind": h.get("kind") or "", "date": valid_date(h.get("date")),
                     "reg_no": str(h["reg_no"]) if h.get("reg_no") else None} for h in doc["history"]],
        "body": [node(u) for u in doc["body"]],
        "addenda": [{"header": a["header"], "kind": a.get("kind") or None, "date": valid_date(a.get("date")),
                     "reg_no": str(a["reg_no"]) if a.get("reg_no") else None,
                     "children": [node(u) for u in a["units"]]} for a in doc["addenda"]],
        "appendices": [{"kind": a["kind"], "num": a.get("num") or "", "title": a.get("title"),
                        "related": a.get("related"), "text": "\n".join(a.get("lines") or []),
                        "tables": [t["html"] for t in a.get("tables") or []]} for a in doc["appendices"]],
    }


def to_a_html(stem):
    """원본에서 뽑은 줄·표(data/extracted/blocks) → A안 HTML (줄마다 <p>, 표는 <table>)"""
    from html import escape
    blocks = json.loads((EXTRACTED / f"{stem}.json").read_text(encoding="utf-8"))
    parts = []
    for b in blocks:
        if b["type"] == "p":
            parts += [f"<p>{escape(x.strip())}</p>" for x in b["text"].split("\n") if x.strip()]
        else:
            parts.append(table_to_html(b))
    return "\n".join(parts)


def main(out):
    out = Path(out)
    (out / "versions").mkdir(parents=True, exist_ok=True)
    groups, folders, boards = regulation_groups(), raw_folders(), board_meta()
    regs, versions, bad = [], [], []
    for rid in sorted(groups, key=int):
        g = groups[rid]
        meta = regulation_meta(g, boards)
        plan = plan_regulation(g, folders)
        ids = []
        for i, (path, date, opts) in enumerate(plan["versions"]):
            vid = f"{rid}@{date}"
            ids.append(vid)
            doc = json.loads(path.read_text(encoding="utf-8"))
            b = to_b(doc, rid, g["name"], date, meta)
            errs = validate(b)
            if errs:
                bad.append((vid, errs[:3]))
            (out / "versions" / f"{vid}.json").write_text(json.dumps(b, ensure_ascii=False, indent=1),
                                                          encoding="utf-8")
            last = i == len(plan["versions"]) - 1
            versions.append({
                "version_id": vid, "reg_id": rid, "name": g["name"], "date": date,
                "site_date": RE_FILE_FULL.match(path.name).group(2),
                "status": ("폐지" if plan["repealed"] else "현행") if last else "개정됨",
                "source_file": path.stem})
        regs.append({"reg_id": rid, "name": g["name"], "category": meta["category"],
                     "department": meta["department"], "status": "폐지" if plan["repealed"] else "현행",
                     "repealed_date": plan["repealed_date"], "versions": ids,
                     "current_version": None if plan["repealed"] else (ids[-1] if ids else None)})
    (out / "regulations.json").write_text(json.dumps(regs, ensure_ascii=False, indent=1), encoding="utf-8")
    (out / "versions.json").write_text(json.dumps(versions, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"규정 {len(regs)}개 (현행 {sum(r['status'] == '현행' for r in regs)}, 폐지 "
          f"{sum(r['status'] == '폐지' for r in regs)}), 버전 {len(versions)}개, 양식 오류 {len(bad)}개")
    for vid, errs in bad[:10]:
        print("  ", vid, errs)


if __name__ == "__main__":
    main(sys.argv[1])
