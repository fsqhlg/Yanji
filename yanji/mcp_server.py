"""Optional stdio tool server. Only fixed public sources; no access to the application DB."""

from typing import Annotated

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from pydantic import Field

from . import network
from .contracts import Strict, Transient, Unavailable
from .retrieval import rank
from .store import NOTES

server = FastMCP("yanji-sources", log_level="WARNING")
Query = Annotated[str, Field(min_length=1, max_length=200)]
LOCAL = ToolAnnotations(readOnlyHint=True, openWorldHint=False)
WEB = ToolAnnotations(readOnlyHint=True, openWorldHint=True)


class Page(Strict):
    documents: list[dict[str, str]]
    retry_after: int | None = None
    blocked: bool = False


@server.tool(annotations=LOCAL)
def search_library(query: Query) -> Page:
    """按 BM25 搜索内置技术笔记。不会读取任务、用户文档或收藏。"""
    return Page(documents=rank(NOTES, query)[:6])


async def _fetch(source, query):
    try:
        return Page(documents=await network.search_async(source, query))
    except Transient as exc:
        return Page(documents=[], retry_after=exc.delay)
    except Unavailable:
        return Page(documents=[], blocked=True)


@server.tool(annotations=WEB)
async def search_arxiv(query: Query) -> Page:
    """查询 arXiv 论文摘要，会向 export.arxiv.org 发送关键词。调用方须先确认。"""
    return await _fetch("arxiv", query)


@server.tool(annotations=WEB)
async def search_wiki(query: Query) -> Page:
    """查询中文维基百科导言，会向 zh.wikipedia.org 发送关键词。调用方须先确认。"""
    return await _fetch("wiki", query)


if __name__ == "__main__":
    server.run(transport="stdio")
