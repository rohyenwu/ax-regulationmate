# 규정 검색 API (search 컨테이너)
FROM python:3.11-slim

WORKDIR /app
RUN pip install --no-cache-dir neo4j python-dotenv numpy fastapi "uvicorn[standard]" jsonschema olefile lxml

COPY search/ search/
COPY graph/import_graph.py graph/load.py graph/refs.py graph/update.py graph/
COPY parser/split.py parser/hwp_extract.py parser/
COPY sync/ sync/
COPY docker/entrypoint.py docker/

EXPOSE 8000
CMD ["python", "-u", "docker/entrypoint.py"]
