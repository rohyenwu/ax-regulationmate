"""MCP 서버: Claude Desktop 같은 MCP 클라이언트가 규정집을 찾아볼 수 있게 도구 두 개를 내준다.

  search_regulations  질문 → 관련 조문 원문 (retriever.retrieve). 우리 쪽 LLM은 쓰지 않는다
  ask_regulation      질문 → 조문을 근거로 한 답변 + 근거 목록 (answer.answer). 답변 LLM(.env의 키)을 쓴다

대화는 클라이언트가 들고 있으므로 여기서는 세션·대화 기억(service/chat.py)을 쓰지 않는다.
클라이언트의 LLM이 앞 대화를 반영해 온전한 질문을 만들어 보내야 하고, 도구 설명에 그렇게 적어 두었다.

공식 mcp 파이썬 패키지 2.x 기준이다 (pip install mcp). 1.x의 FastMCP는 2.x에서 MCPServer로 이름이 바뀌었다.
지금은 로컬 stdio 전용이다: 클라이언트가 이 파일을 자식 프로세스로 띄우고 표준 입출력으로 말한다.
그래서 이 프로세스는 표준 출력에 아무것도 찍으면 안 된다 (print 금지. 로그는 표준 오류로).

실행은 클라이언트가 한다. Claude Desktop이면 설정 파일(claude_desktop_config.json)의 mcpServers에
  "ax-regulation": {"command": "<python.exe 전체 경로>", "args": ["<이 파일의 전체 경로>"]}
검색 서버(docker compose start)가 떠 있어야 하고, 루트 .env의 USE_FAKE_SEARCH=0 이어야 실제 조문이 나온다.
"""
import datetime
import logging
import sys
import urllib.error
from pathlib import Path
from typing import Annotated

import anyio
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

sys.path.insert(0, str(Path(__file__).resolve().parent))
from answer import answer, article_name, now_text, when_text  # noqa: E402
from retriever import retrieve, search_url, use_fake  # noqa: E402

log = logging.getLogger("service.mcp")

FAKE_NOTICE = ("[주의] 검색이 가짜 모드(USE_FAKE_SEARCH)라서 아래는 시험용 가짜 조문입니다. "
               "실제 규정 내용이 아니니 사용자에게 사실처럼 전하지 마세요.\n\n")

server = MCPServer(
    "ax-regulation",
    title="금오공대 규정집",
    instructions=(
        "국립금오공과대학교 규정집(학칙, 규정, 시행세칙 등 216개 규정의 역대 판)을 찾아보는 도구다. "
        "학교 규정에 관한 질문은 기억으로 답하지 말고 search_regulations로 조문을 찾아 그 내용으로 답한다. "
        "답할 때는 규정 이름, 조 번호, 개정일(어느 판인지)을 밝힌다. 조문에 없는 내용은 지어내지 않는다."),
)

Question = Annotated[str, Field(
    min_length=1,
    description=("규정에 관한 질문 한 문장(한국어). 검색은 이 글만 보고 찾으므로, 앞 대화를 몰라도 뜻이 통하게 "
                 "규정 이름·대상자·조건을 다 넣어 쓴다. 과거 시점을 묻는 것이면 질문 안에 시점을 넣는다 "
                 "(예: '2021년에', '개정 전에는'). 시점이 없으면 현행 규정에서 찾는다."))]
K = Annotated[int, Field(ge=1, le=20, description="가져올 조문 개수")]
Today = Annotated[str | None, Field(
    pattern=r"^\d{4}-\d{2}-\d{2}$",
    description="'작년', '지난 학기' 같은 표현의 기준이 될 오늘 날짜(YYYY-MM-DD). 비우면 서버 날짜")]

READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=False)


def _check_today(today):
    if today:
        try:
            datetime.date.fromisoformat(today)
        except ValueError as e:  # 2026-02-30 같은 없는 날짜
            raise ToolError(f"today가 실제 날짜가 아닙니다: {today}") from e


def _search_error(e):
    return ToolError(
        f"규정 검색 서버({search_url()})에 연결하지 못했습니다 ({type(e).__name__}). "
        "프로젝트 폴더에서 `docker compose start`로 검색 서버를 켠 뒤 다시 시도하세요.")


def _article(r):
    return (f'[{r["rank"]}] {r["reg_name"]} {article_name(r["num"])}({r["title"]})\n'
            f'이 글이 들어 있는 판(개정일): {", ".join(r["versions"])}\n'
            f'{now_text(r)}'
            f'본문:\n{r["text"]}')


@server.tool(title="규정 조문 검색", annotations=READ_ONLY)
async def search_regulations(question: Question, k: K = 5, today: Today = None) -> str:
    """국립금오공과대학교 규정집에서 질문과 관련된 조문 원문을 찾는다.

    질문이 묻는 시점에 시행 중이던 판에서 관련도 순으로 뽑는다. 관련도 순이라 답과 상관없는 조문이 섞여 있으니,
    모두 읽고 질문에 실제로 답이 되는 조문만 근거로 쓴다. 각 조문의 '지금' 줄은 그 글이 현재도 시행 중인지
    (현행 / 개정됨 / 현행 규정 아님)를 알려 준다. 조문으로 답할 수 없으면 추측하지 말고 확인되지 않는다고 말한다.

    답변 작성 규칙:
    - 학교 규정에 관한 질문은 기억으로 답하지 말고 이 도구로 찾은 조문으로 답한다.
    - 첫 문장에 적용 대상과 근거 규정의 이름, 개정일을 밝힌다. 개정일은 '이 글이 들어 있는 판' 가운데
      질문이 묻는 시점에 맞는 가장 최근 날짜다.
    - 종류별로 기간, 조건, 서류가 다르면 표로, 나머지는 짧은 항목으로 정리한다.
    - 내용마다 (규정명 제N조)를 붙인다. 규정명은 생략하지 않는다.
    - 조문에서 확인하지 못한 내용은 확인되지 않았다고 따로 밝힌다.
    - 답변 끝에 "출처: 규정명 제N조 (개정일)" 목록을 적는다.
    - 간단한 질문에는 표 없이 짧게 답하되 근거 조문은 밝힌다.
    """
    _check_today(today)
    try:
        found = await anyio.to_thread.run_sync(lambda: retrieve(question, today=today, k=k))
    except (urllib.error.URLError, OSError) as e:
        log.exception("검색 오류")
        raise _search_error(e) from e
    head = FAKE_NOTICE if use_fake() else ""
    if not found["results"]:
        return head + f"검색한 시점: {when_text(found['when'])}\n관련 조문을 찾지 못했습니다."
    return (head + f"검색한 시점: {when_text(found['when'])}\n조문 {len(found['results'])}개 (관련도 순)\n\n"
            + "\n\n".join(_article(r) for r in found["results"]))


@server.tool(title="규정 질의응답", annotations=READ_ONLY)
async def ask_regulation(question: Question, k: K = 5, today: Today = None) -> str:
    """국립금오공과대학교 규정에 관한 질문에, 조문을 찾아 읽고 쓴 답변과 근거 조문 목록을 돌려준다.

    조문 검색과 답변 작성을 서버가 한 번에 한다 (10~30초 걸린다). 답변의 [1], [2]는 아래 근거 목록의 번호다.
    조문 원문을 직접 읽고 판단하려면 search_regulations를 쓴다.

    출처 표기 규칙 (이 답변을 사용자에게 전할 때):
    - 내용마다 [1] 같은 번호 대신 근거 목록에서 찾은 (규정명 제N조)를 붙인다. 규정명은 생략하지 않는다.
    - 답변 끝에 "출처: 규정명 제N조 (개정일)" 목록을 적는다.
    """
    _check_today(today)
    try:
        out = await anyio.to_thread.run_sync(lambda: answer(question, today=today, k=k))
    except (urllib.error.URLError, OSError) as e:
        log.exception("검색 오류")
        raise _search_error(e) from e
    except Exception as e:  # 답변 LLM 쪽 오류 (키 없음, 한도, 모델 이름 등). 키가 새지 않게 종류만 알린다
        log.exception("답변 LLM 오류")
        raise ToolError(f"답변을 만들지 못했습니다 ({type(e).__name__}). 서버의 .env 설정과 답변 LLM 상태를 확인하세요.") from e
    text = (FAKE_NOTICE if use_fake() else "") + out["answer"]
    if out["citations"]:
        text += "\n\n근거 조문\n" + "\n".join(
            f'[{c["n"]}] {c["reg_name"]} {article_name(c["num"])}({c["title"]}) · 개정일 {", ".join(c["versions"])}'
            + (" · 현행" if c["is_current"] else " · 현행 아님" if c["is_current"] is not None else "")
            for c in out["citations"])
    return text


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, stream=sys.stderr)
    server.run()  # stdio
