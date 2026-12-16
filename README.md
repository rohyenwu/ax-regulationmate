# 금오공대 규정 GraphRAG — 그래프·검색

규정 질문을 받아서, 질문이 묻는 **시점에 시행 중이던 판**의 조문을 찾아 주는 검색 API.

## 바로 써 보기 (Docker)

필요: [Docker Desktop](https://www.docker.com/products/docker-desktop/), 디스크 여유 약 15GB

```powershell
git clone https://github.com/rohyenwu/ax-regulationmate.git
cd ax-regulationmate
docker compose up -d
```

처음 한 번은 **10~20분** 걸린다 (그래프·임베딩 파일 받기 → 그래프 채우기 → LLM 모델 약 7GB 받기).
금오AI 키가 있으면 루트 `.env`에 `KUMOH_AI_API_KEY`·`KUMOH_AI_MODEL`을 넣고 띄운다 → 시점 판단을 금오AI가 해서 9b 모델(약 6GB)을 안 받고, 질문도 빨라진다.
진행 상황 보기:
```powershell
docker compose logs -f search
```
`준비 끝 → http://localhost:8000/docs`가 나오면 준비 완료. 두 번째부터는 1분 안에 뜬다.

### 질문 보내기
- 브라우저: http://localhost:8000/docs → `POST /search` → **Try it out**
- 코드:
```python
import requests
r = requests.post("http://localhost:8000/search",
                  json={"question": "2021년에 학교 유료주차장은 몇 시부터 몇 시까지 운영했어?"})
print(r.json())
```

입력·출력 양식은 [search/README.md](search/README.md) 참고.

### 끄기 / 처음부터 다시
```powershell
docker compose down        # 끄기 (데이터·모델은 남음)
docker compose down -v     # 데이터·모델까지 지우기
```

### 참고
- CPU만 있으면 질문당 10~20초. NVIDIA GPU가 있으면 `docker-compose.yml`의 GPU 주석 4줄을 풀면 빨라진다.
- 컨테이너 3개: `neo4j`(규정 그래프), `ollama`(임베딩 모델, 금오AI를 안 쓰면 LLM도), `search`(API, 포트 8000)

## 폴더

| 폴더 | 내용 |
|---|---|
| `parser/` | 규정 HWP → 조·항·호 JSON |
| `graph/` | JSON → Neo4j 그래프 (판 관리, 인용 연결, 새 판 추가), 그래프 내보내기·채우기 |
| `search/` | `search()` 본체와 API (`search/README.md`) |
| `experiments/` | 검색 방법 시험 스크립트 |
| `docker/` | search 컨테이너 시작 스크립트 |

## 데이터 다시 만들기 (그래프를 바꿨을 때, 관리자용)
```powershell
python graph/export_graph.py                 # → data/release/graph.jsonl.gz
python experiments/embed_all.py              # → experiments/emb_cache/ (판이 바뀌었을 때만)
```
`graph.jsonl.gz`와 `emb_cache.zip`(all_docs.json + all_qwen.npy)을 GitHub Release `data-v1`에 올린다.
