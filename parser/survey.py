"""규정집 원문 전수 추출 + 구조 특징 집계.

사용: python parser/survey.py <규정집 디렉터리> <출력 디렉터리>
 - <출력>/blocks/<파일명>.json : 추출된 블록
 - <출력>/survey.csv          : 파일별 구조 특징
"""
import csv
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from hwp_extract import extract, flatten_text  # noqa: E402

RE = {
    "jang": re.compile(r"^\s*제\s*\d+\s*장\s"),
    "jeol": re.compile(r"^\s*제\s*\d+\s*절\s"),
    "jo": re.compile(r"^\s*제\s*\d+\s*조(?:의\s*\d+)?\s*[\(（]"),
    "jo_loose": re.compile(r"^\s*제\s*\d+\s*조(?:의\s*\d+)?"),
    "hang": re.compile(r"^\s*[①-⑳]"),
    "ho": re.compile(r"^\s*\d+\.\s"),
    "mok": re.compile(r"^\s*[가-하]\.\s"),
    "buchik": re.compile(r"^\s*부\s*칙"),
    "byeolpyo": re.compile(r"^\s*[\[［<〔]?\s*별\s*표"),
    "byeolji": re.compile(r"^\s*[\[［<〔]?\s*별\s*지"),
    "history": re.compile(r"(제정|개정|전부개정)\s*\d{4}\s*\.\s*\d{1,2}\s*\.\s*\d{1,2}"),
}


def iter_paras(blocks, in_table=False):
    for b in blocks:
        if b["type"] == "p":
            yield b["text"], in_table
        else:
            for c in b["cells"]:
                yield from iter_paras(c["blocks"], True)


def features(blocks):
    f = {k: 0 for k in RE}
    f.update({k + "_in_table": 0 for k in ("jo", "hang")})
    n_p = n_tp = 0
    for text, in_tbl in iter_paras(blocks):
        if not text.strip():
            continue
        n_tp += in_tbl
        n_p += 1
        for k, r in RE.items():
            if r.search(text):
                f[k] += 1
                if in_tbl and k in ("jo", "hang"):
                    f[k + "_in_table"] += 1
    top_tables = [b for b in blocks if b["type"] == "table"]
    f.update(
        paras=n_p,
        paras_in_table=n_tp,
        tables=len(top_tables),
        max_table_cells=max([len(t["cells"]) for t in top_tables] or [0]),
        first_line=next((t.strip() for t, _ in iter_paras(blocks) if t.strip()), "")[:60],
        has_daebi=int(any("대비표" in t.replace(" ", "") for t, _ in iter_paras(blocks))),
        has_hyeonhaeng=int(any(re.sub(r"\s", "", t) in ("현행", "현행조문") for t, _ in iter_paras(blocks))),
        chars=sum(len(t) for t, _ in iter_paras(blocks)),
    )
    return f


def main(src, out):
    src, out = Path(src), Path(out)
    (out / "blocks").mkdir(parents=True, exist_ok=True)
    files = sorted(p for p in (src / "raw").rglob("*") if p.is_file())
    rows = []
    for i, p in enumerate(files, 1):
        m = re.match(r"(\d+)_(전문|대비표|[^_]*)_(\d{4}-\d{2}-\d{2}|)_?(\d+)_", p.name)
        row = {
            "file": str(p.relative_to(src)),
            "category_dir": p.parent.name,
            "article_no": m.group(1) if m else "",
            "kind": m.group(2) if m else "",
            "date": m.group(3) if m else "",
            "ext": p.suffix.lstrip("."),
        }
        try:
            blocks = extract(p)
            (out / "blocks" / (p.stem + ".json")).write_text(
                json.dumps(blocks, ensure_ascii=False), encoding="utf-8")
            row.update(features(blocks), status="ok", error="")
        except Exception as e:  # noqa: BLE001
            row.update(status="error", error=f"{type(e).__name__}: {e}"[:200])
        rows.append(row)
        if i % 200 == 0:
            print(f"{i}/{len(files)}", flush=True)
    keys = list(dict.fromkeys(k for r in rows for k in r))
    with open(out / "survey.csv", "w", newline="", encoding="utf-8-sig") as fp:
        w = csv.DictWriter(fp, fieldnames=keys)
        w.writeheader()
        w.writerows(rows)
    print("done", len(rows), "errors", sum(r["status"] != "ok" for r in rows))


if __name__ == "__main__":
    main(*sys.argv[1:3])
