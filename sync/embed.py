"""그래프가 바뀐 규정 하나에 맞춰 검색용 임베딩 파일을 고친다 (전체를 다시 만들지 않음).

임베딩 파일 (search/search.py Index가 읽음, 폴더는 SEARCH_EMB_DIR)
  all_docs.json   조 하나(판 하나의 조)마다 {id, reg_id, reg, date, cur, num, title, t}
  all_texts.json  서로 다른 임베딩 글 목록 (t = 여기서 몇 번째). 없을 수 있음 (배포용 emb_cache.zip에는 없음)
  all_qwen.npy    글마다 벡터 하나 (길이 1)

하는 일
  - 그 규정의 판별 현행 여부(cur)를 그래프에 맞게 고친다 (개정되면 옛 현행이 개정됨으로, 폐지되면 전부 아님)
  - 새 판의 조를 추가한다. 글이 그 규정의 옛 판 조와 같으면 그 글(t)을 그대로 쓰고,
    처음 보는 글만 임베딩한다 → 같은 글끼리 묶이는 것(검색 결과 versions·from·until)이 유지된다
"""
import json
import os
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from search.time_llm import post  # noqa: E402  (Ollama 호출)

EMB_MODEL = "qwen3-embedding:0.6b"

# 조 하나의 임베딩 글 재료. 아래 항·호·목 글은 원문 순서대로
Q_ARTICLES = (
    "MATCH (r:Regulation {reg_id: $r})-[:CONTAINS]->(a:Article) "
    "OPTIONAL MATCH p = (a)-[:CONTAINS*]->(c) WHERE c.text IS NOT NULL "
    "WITH r, a, c, [x IN relationships(p) | x.order] AS ord ORDER BY ord "
    "WITH r, a, collect(c.text) AS kids "
    "RETURN a.id AS id, r.reg_id AS reg_id, r.name AS reg, toString(r.effective_date) AS date, "
    "r.is_current AS cur, a.num AS num, coalesce(a.title, '') AS title, coalesce(a.text, '') AS text, kids")


def emb_dir():
    return Path(os.environ.get("SEARCH_EMB_DIR", ROOT / "experiments" / "emb_cache"))


def make_text(r):
    """experiments/embed_all.py와 같은 모양: '규정이름 제N조(제목) 본문 항호목…' (1500자까지)"""
    body = " ".join([r["text"]] + list(r["kids"]))
    return f"{r['reg']} 제{r['num']}조({r['title']}) {body}"[:1500]


def embed(texts):
    out = []
    for i in range(0, len(texts), 32):
        vec = np.array(post("/api/embed", {"model": EMB_MODEL, "input": texts[i:i + 32]})["embeddings"],
                       dtype=np.float32)
        out.append(vec / np.linalg.norm(vec, axis=1, keepdims=True))
    return np.vstack(out) if out else np.zeros((0, 1024), dtype=np.float32)


def update_regulation(driver, reg_id, folder=None):
    """규정 reg_id의 조들을 그래프와 맞춘다. 반환 {"articles": 새로 넣은 조, "new_texts": 새로 임베딩한 글}"""
    folder = Path(folder or emb_dir())
    docs = json.loads((folder / "all_docs.json").read_text(encoding="utf-8"))
    texts_path = folder / "all_texts.json"
    texts = json.loads(texts_path.read_text(encoding="utf-8")) if texts_path.exists() else None
    V = np.load(folder / "all_qwen.npy")

    rows = driver.execute_query(Q_ARTICLES, r=reg_id).records
    fresh = {r["id"]: make_text(r) for r in rows}
    old = {d["id"]: d for d in docs if d["reg_id"] == reg_id}

    # 옛 판 조의 (지금 방식으로 만든 글 → 원래 쓰던 t). 같은 글이면 새 판도 그 t를 쓴다
    same_as_old = {fresh[i]: d["t"] for i, d in old.items() if i in fresh}
    text_idx = {t: i for i, t in enumerate(texts or [])}

    keep = [d for d in docs if d["reg_id"] != reg_id]
    new_texts, added = [], 0
    for r in rows:
        f = fresh[r["id"]]
        if r["id"] in old:
            t = old[r["id"]]["t"]
        elif f in same_as_old:
            t = same_as_old[f]
        elif f in text_idx:
            t = text_idx[f]
        else:
            t = len(V) + len(new_texts)
            text_idx[f] = t
            new_texts.append(f)
        if r["id"] not in old:
            added += 1
        keep.append({"id": r["id"], "reg_id": r["reg_id"], "reg": r["reg"], "date": r["date"], "cur": r["cur"],
                     "num": r["num"], "title": r["title"], "t": t})
    if new_texts:
        V = np.vstack([V, embed(new_texts)])
        if texts is not None:
            texts += new_texts

    # 다 만든 뒤 한꺼번에 바꿔 쓴다 (중간에 끊겨도 옛 파일은 그대로)
    names = ["all_docs.json", "all_qwen.npy"] + (["all_texts.json"] if texts is not None else [])
    tmp = {name: folder / (name + ".tmp") for name in names}
    tmp["all_docs.json"].write_text(json.dumps(keep, ensure_ascii=False), encoding="utf-8")
    if texts is not None:
        tmp["all_texts.json"].write_text(json.dumps(texts, ensure_ascii=False), encoding="utf-8")
    with open(tmp["all_qwen.npy"], "wb") as f:
        np.save(f, V)
    for name, p in tmp.items():
        os.replace(p, folder / name)
    return {"articles": added, "new_texts": len(new_texts)}
