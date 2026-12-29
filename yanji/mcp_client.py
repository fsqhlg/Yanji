"""A pinned, local stdio peer. The model never controls the process, path or tool map."""

import asyncio
import os
import re
import sys
from pathlib import Path

from pydantic import Field, ValidationError

from .contracts import Strict, Transient, Unavailable
from .retrieval import valid_link

TOOLS = {"library": "search_library", "wiki": "search_wiki", "arxiv": "search_arxiv"}


class Item(Strict):
    title: str = Field(min_length=1, max_length=180)
    url: str = Field(min_length=1, max_length=600)
    text: str = Field(min_length=1, max_length=6000)


class Results(Strict):
    documents: list[Item] = Field(max_length=6)
    retry_after: int | None = Field(default=None, ge=0)
    blocked: bool = False


def checked_results(source, data):
    try:
        page = Results.model_validate(data)
    except ValidationError as exc:
        raise Unavailable("MCP 返回格式不符合约定") from exc
    if page.retry_after is not None:
        raise Transient("MCP 数据源暂时不可用", page.retry_after)
    if page.blocked:
        raise Unavailable("MCP 数据源拒绝请求")
    for doc in page.documents:
        if not valid_link(doc.url):
            raise Unavailable("MCP 结果包含非 HTTPS 链接")
        if source == "wiki" and not re.fullmatch(
            r"https://zh\.wikipedia\.org/\?curid=\d+", doc.url
        ):
            raise Unavailable("MCP 条目链接不属于已选数据源")
        if source == "arxiv" and not re.fullmatch(r"https://arxiv\.org/abs/[\w./-]+", doc.url):
            raise Unavailable("MCP 论文链接不属于已选数据源")
    return [doc.model_dump() for doc in page.documents]


async def invoke(source, query):
    if source not in TOOLS:
        raise Unavailable("未知 MCP 工具")
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    env = {
        k: v
        for k, v in os.environ.items()
        if k.lower()
        in (
            "http_proxy",
            "https_proxy",
            "no_proxy",
            "ssl_cert_file",
            "ssl_cert_dir",
            "yanji_user_agent",
        )
    }
    peer = StdioServerParameters(
        command=sys.executable,
        args=["-m", "yanji.mcp_server"],
        cwd=Path(__file__).parents[1],
        env=env,
    )
    name = TOOLS[source]
    async with (
        asyncio.timeout(40),
        stdio_client(peer) as (reader, writer),
        ClientSession(reader, writer) as session,
    ):
        await session.initialize()
        tools = (await session.list_tools()).tools
        tool = next((t for t in tools if t.name == name), None)
        if not tool or set(tool.inputSchema.get("properties", {})) != {"query"}:
            raise Unavailable("MCP 缺少预期的只读检索工具")
        result = await session.call_tool(name, {"query": query})
    if result.isError:
        raise Unavailable("MCP 调用失败")
    return checked_results(source, result.structuredContent)


def search(source, query):
    try:
        return asyncio.run(invoke(source, query))
    except (Transient, Unavailable):
        raise
    except TimeoutError as exc:
        raise Transient("MCP 服务超时") from exc
    except Exception as exc:
        raise Unavailable("无法连接检索服务，请检查 MCP 依赖") from exc
