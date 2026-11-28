"""모든 버전 조 임베딩 (qwen3-embedding:0.6b). 같은 글은 한 번만. 중간 저장해서 끊겨도 이어서 함."""
import json, sys, time, urllib.request
from pathlib import Path
import numpy as np
sys.path.insert(0, r"C:\code\AX공모전\graph")
from load import connect

OUT = Path(__file__).parent / "emb_cache"
MODEL = "qwen3-embedding:0.6b"
Q = ("MATCH (r:Regulation{cur})-[:CONTAINS]->(a:Article) "
     "OPTIONAL MATCH (a)-[:CONTAINS*]->(c) WHERE c.text IS NOT NULL "
     "WITH r, a, collect(c.text) AS kids "
     "RETURN a.id AS id, r.reg_id AS reg_id, r.name AS reg, toString(r.effective_date) AS date, "
     "r.is_current AS cur, a.num AS num, coalesce(a.title,'') AS title, coalesce(a.text,'') AS text, kids")

def make(r):
    body = " ".join([r["text"]] + r["kids"])
    return f"{r['reg']} 제{r['num']}조({r['title']}) {body}"[:1500]

with connect() as dr:
    allrows = dr.execute_query(Q.format(cur="")).records
    currows = dr.execute_query(Q.format(cur=" {is_current: true}")).records

docs = [{"id": r["id"], "reg_id": r["reg_id"], "reg": r["reg"], "date": r["date"], "cur": r["cur"],
         "num": r["num"], "title": r["title"], "text": make(r)} for r in allrows]
uniq = sorted({d["text"] for d in docs})
idx = {t: i for i, t in enumerate(uniq)}
for d in docs:
    d["t"] = idx[d["text"]]
(OUT / "all_docs.json").write_text(json.dumps([{k: v for k, v in d.items() if k != "text"} for d in docs],
                                              ensure_ascii=False), encoding="utf-8")
(OUT / "all_texts.json").write_text(json.dumps(uniq, ensure_ascii=False), encoding="utf-8")

V = np.zeros((len(uniq), 1024), dtype=np.float32)
done = np.zeros(len(uniq), dtype=bool)
part = OUT / "all_part.npz"
if part.exists():
    z = np.load(part); V, done = z["V"], z["done"]
# 어제 현행 임베딩 재사용
old = OUT / "ollama_qwen3-embedding_0.6b.npy"
if old.exists():
    D = np.load(old)
    if len(D) == len(currows):
        for r, v in zip(currows, D):
            i = idx.get(make(r))
            if i is not None:
                V[i], done[i] = v, True
print(f"조 {len(docs)}개, 서로 다른 글 {len(uniq)}개, 이미 있음 {done.sum()}개", flush=True)

todo = np.where(~done)[0]
t0 = time.time()
for b in range(0, len(todo), 32):
    ids = todo[b:b + 32]
    body = {"model": MODEL, "input": [uniq[i] for i in ids]}
    req = urllib.request.Request("http://127.0.0.1:11434/api/embed", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=600) as r:
        vec = np.array(json.loads(r.read())["embeddings"], dtype=np.float32)
    V[ids] = vec / np.linalg.norm(vec, axis=1, keepdims=True)
    done[ids] = True
    if (b // 32) % 10 == 9:
        np.savez(part, V=V, done=done)
        n = b + len(ids)
        print(f"{n}/{len(todo)}  {time.time()-t0:.0f}초, 남은 예상 {(time.time()-t0)/n*(len(todo)-n)/60:.0f}분", flush=True)
np.save(OUT / "all_qwen.npy", V)
print(f"끝 {time.time()-t0:.0f}초", flush=True)
