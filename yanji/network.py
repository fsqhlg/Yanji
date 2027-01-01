"""No URL tool. Only parameterized, fixed HTTPS endpoints can receive approved queries."""

import asyncio
import json
import math
import os
import re
import subprocess
import sys
import time
from email.utils import parsedate_to_datetime
from functools import lru_cache
from pathlib import Path

import httpx

from .contracts import Transient, Unavailable

PARSE_SCRIPT = Path(__file__).with_name("parse_worker.py")
ENDPOINTS = {
    "arxiv": "https://export.arxiv.org/api/query",
    "wiki": "https://zh.wikipedia.org/w/api.php",
}
MAX_RESPONSE = 1_048_576


def _isolated(source, data=b""):
    try:
        child = subprocess.run(
            [sys.executable, "-I", "-S", str(PARSE_SCRIPT), source],
            input=data,
            capture_output=True,
            timeout=5,
            env={},
            close_fds=True,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Unavailable("隔离解析进程不可用") from exc
    if child.returncode:
        if child.returncode in (70, 71):
            raise Unavailable("无法启用 Linux seccomp，已关闭联网检索")
        raise Unavailable("无法安全解析检索结果")
    return child.stdout


@lru_cache
def sandbox_ready():
    try:
        _isolated("probe")
        return True
    except Unavailable:
        return False


def params(source, query):
    if source == "arxiv":
        # No user supplied API query syntax or filters.
        words = re.findall("[a-zA-Z0-9]+", query)[:10]
        if not words:
            raise Unavailable("arXiv 需要英文检索词")
        return {
            "search_query": " AND ".join('all:"' + w + '"' for w in words),
            "max_results": 6,
            "sortBy": "relevance",
        }
    if source == "wiki":
        return {
            "action": "query",
            "format": "json",
            "formatversion": 2,
            "generator": "search",
            "gsrsearch": query,
            "gsrlimit": 5,
            "gsrnamespace": 0,
            "prop": "extracts",
            "explaintext": 1,
            "exintro": 1,
            "exchars": 1200,
            "exlimit": 5,
            "variant": "zh-cn",
        }
    raise Unavailable("数据源未授权")


def status_check(response):
    code = response.status_code
    if code in (408, 425, 429) or 500 <= code < 600:
        hint = response.headers.get("retry-after", "0")
        if hint.isascii() and hint.isdigit() and len(hint) <= 6:
            raise Transient(f"远程服务返回 {code}", int(hint))
        try:
            retry_at = parsedate_to_datetime(hint).timestamp()
        except (ValueError, TypeError, OverflowError, OSError) as exc:
            raise Unavailable("远程服务要求稍后重试，请检查服务状态") from exc
        raise Transient(f"远程服务返回 {code}", max(0, math.ceil(retry_at - time.time())))
    if code != 200:
        raise Unavailable(f"远程服务拒绝请求（{code}），未跟随跳转")


async def _request_bytes(
    url,
    *,
    budget=16,
    transport=None,
    trust_env=True,
    connect_timeout=None,
    validate_status=status_check,
    **options,
):
    # HTTPX's own timeouts bound inactivity in each phase. The outer deadline
    # also spans incremental headers, body reads and the wait for end-of-stream.
    loop = asyncio.get_running_loop()
    deadline = loop.time() + budget
    phases = (
        budget
        if connect_timeout is None
        else httpx.Timeout(budget, connect=min(budget, connect_timeout))
    )

    def check_time():
        # Buffered reads may complete without ever yielding to the timer.
        if loop.time() >= deadline:
            raise Transient("远程服务超时")

    try:
        async with (
            asyncio.timeout_at(deadline),
            httpx.AsyncClient(
                timeout=phases, follow_redirects=False, transport=transport, trust_env=trust_env
            ) as client,
        ):
            check_time()
            method = "POST" if "json" in options else "GET"
            async with client.stream(method, url, **options) as response:
                check_time()
                validate_status(response)
                if response.headers.get("content-encoding", "identity").lower() not in (
                    "",
                    "identity",
                ):
                    raise Unavailable("不接受压缩的远程响应")
                data = bytearray()
                async for chunk in response.aiter_bytes():
                    check_time()
                    if len(data) + len(chunk) > MAX_RESPONSE:
                        raise Unavailable("远程响应超出大小限制")
                    data.extend(chunk)
        check_time()
        return bytes(data)
    except (TimeoutError, httpx.TimeoutException) as exc:
        raise Transient("远程服务超时") from exc
    except httpx.TransportError as exc:
        raise Transient("连接暂时不可用") from exc


def request_bytes(url, *, timeout=16, transport=None, trust_env=True, **options):
    """Synchronous worker entry. No detached request thread or transport retry."""
    return asyncio.run(
        _request_bytes(url, budget=timeout, transport=transport, trust_env=trust_env, **options)
    )


def search(source, query, *, transport=None):
    return asyncio.run(search_async(source, query, transport=transport))


async def search_async(source, query, *, transport=None):
    options = params(source, query)
    if not sandbox_ready():
        raise Unavailable("当前系统缺少隔离解析能力，无法联网")
    agent = os.getenv("YANJI_USER_AGENT", "YanjiResearch/0.3 (personal research; single user)")
    data = await _request_bytes(
        ENDPOINTS[source],
        params=options,
        headers={"User-Agent": agent, "Accept-Encoding": "identity"},
        transport=transport,
    )
    return json.loads(_isolated(source, data))
