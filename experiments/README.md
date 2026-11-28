# 검색 시험 스크립트 (2026-11-19 시험에 쓴 것)

정리된 코드가 아니라 시험용. `search()` 함수는 아직 없음.

| 파일 | 하는 일 |
|---|---|
| `embed_all.py` | 모든 판의 조 24,201개(서로 다른 글 7,364개) 임베딩 → `emb_cache/` (qwen3-embedding:0.6b, CPU 약 1시간) |
| `old_test.py` | 옛 판 질문 10개 + 현행 질문 18개, LLM 없이 임베딩만 |
| `route_test.py` | LLM 시점 판단(현행/과거) + 그 판 안 임베딩 검색 |
| `route_test2.py` | **방법 1 본체**: 시점 종류 5개(현행/날짜/직전/제정/과거_모름) 프롬프트·JSON 형식, `in_scope`(버전 필터링), `search` |
| `route_test3.py` | 재라벨 14문항 시험 |
| `testset20.py` | 시험 질문 20개와 정답 (조 + 판) |
| `route_test4.py` | 20문항 방법 1 → Recall@1 0.65, Recall@5 1.00 |
| `nollm20.py` | 20문항 LLM 없이 → Recall@1 0.30, Recall@5 0.80 |
| `method2_test.py` | 20문항 방법 2 (쓰지 않기로 함) → Recall@1 0.50, Recall@5 0.95 |
| `gold20.py`, `gold20b.py` | 정답 판 확인용 |

## 돌리는 법
- 필요: Neo4j 켜기, Ollama에 `qwen3-embedding:0.6b`, `qwen3.5:9b`
- 이 폴더(`experiments/`)에서 실행 (스크립트끼리 상대 경로로 서로 불러 씀)
- 먼저 `python embed_all.py`로 `emb_cache/`를 만들어야 나머지가 돎
