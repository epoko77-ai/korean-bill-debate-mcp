"""Official MCP SDK adapter (optional at import time)."""

from __future__ import annotations

from collections.abc import Callable
from functools import partial, wraps
from typing import Any

from kasm import __version__

from .tools import KasmTools, ServiceContext

# Claude Code moves a longer result into a file instead of showing it to the model.
# The response budget caps an answer at 128 KiB, so this leaves room for every tool.
_TOOL_META = {"anthropic/maxResultSizeChars": 200_000}

# Every connected client loads this text in every session, so it holds only what decides
# which tool to call and how to answer. Each tool describes its own arguments.
_INSTRUCTIONS = (
    "한국 국회의 공식 기록(제1대~제22대)을 찾는 MCP입니다. "
    "법안이나 정책 쟁점의 논의를 묻는 질문에는 explore_issue를 한 번만 호출하세요. 상위 N건은 "
    "limit=N입니다. 같은 내용을 다른 검색 도구로 다시 찾지 마세요. "
    "답변은 읽기 좋은 길이로 정리하세요. 결론부터 쓰고, 쟁점별로 누가 언제 어떤 이유로 "
    "말했는지 짧은 직접 인용과 공식 회의록 링크를 붙이고, 확인한 범위와 확인하지 못한 것을 "
    "끝에 적으세요. 자세한 형식은 결과의 answer_guide에 있습니다. "
    "더 볼 것은 사용자가 원할 때만 여세요. 발언 전문은 get_speech, 앞뒤 문답은 "
    "get_speech_context, 검토보고서는 get_bill_status, 관련 발언 전체는 "
    "explore_issue(detail=\"full\")입니다. "
    "입장은 발언에 있는 것만 쓰고, 의원·정부·전문위원의 말을 섞지 말고, 확인하지 못한 것을 "
    "논의가 없었다고 쓰지 마세요. 일부만 조회한 결과를 전수조사라고 하지 마세요. "
    "start_research는 전건·전수·빠짐없이·역대처럼 전체를 요구한 조사에만 쓰고, 이후에는 각 "
    "응답의 next_action을 따르세요. "
    "원문은 한국어입니다. 영어로 답할 때는 번역 인용임을 밝히세요."
)


def create_server(
    services: ServiceContext,
    *,
    name: str = "Korean Bill & Debate MCP",
    host: str = "127.0.0.1",
    port: int = 8000,
    stateless_http: bool = True,
    transport_security: Any | None = None,
) -> Any:
    """Create a FastMCP server and register the public tools."""

    try:
        import anyio
        from mcp.server.fastmcp import FastMCP
        from mcp.types import ToolAnnotations
    except ImportError as exc:  # pragma: no cover - depends on optional extra
        raise RuntimeError(
            "The official MCP SDK is not installed. Install the package with its MCP extra."
        ) from exc

    implementation = KasmTools(services)
    # FastMCP executes synchronous tools on the ASGI event-loop thread. Legacy
    # local tools can still perform blocking API/SQLite work, so serialize only
    # those calls off-loop. Durable research entry/status/page calls are short
    # queue or object-store operations and use a separate limiter: a slow local
    # search must never head-of-line block status polling for existing jobs.
    legacy_limiter = anyio.CapacityLimiter(1)
    research_limiter = anyio.CapacityLimiter(8)
    server = FastMCP(
        name,
        instructions=_INSTRUCTIONS,
        host=host,
        port=port,
        stateless_http=stateless_http,
        json_response=True,
        transport_security=transport_security,
    )
    # FastMCP does not currently expose the low-level server version in its
    # constructor. Without setting it here, MCP initialize reports the SDK
    # package version instead of this server's release version.
    server._mcp_server.version = __version__
    legacy_methods: tuple[Callable[..., Any], ...] = (
        implementation.search_speeches,
        implementation.get_speech,
        implementation.get_speech_context,
        implementation.list_committees,
        implementation.list_meetings,
        implementation.search_bills,
        implementation.get_bill_status,
        implementation.explore_issue,
    )
    read_annotations = ToolAnnotations(
        readOnlyHint=True,
        destructiveHint=False,
        idempotentHint=True,
        openWorldHint=True,
    )
    research_start_annotations = ToolAnnotations(
        readOnlyHint=True,
        destructiveHint=False,
        # Starting a durable retrieval creates a fresh research capability;
        # clients must follow its research_id rather than silently retrying it.
        idempotentHint=False,
        openWorldHint=True,
    )
    for method in legacy_methods:
        # Ordinary explore_issue calls are blocking bounded live reads again;
        # serialize them with the other request-scoped cache/API operations.
        # Explicit exhaustive calls enqueue quickly but sharing this limiter is
        # preferable to allowing overlapping SQLite/cache mutation.
        limiter = legacy_limiter
        annotations = (
            research_start_annotations
            if method.__name__ == "explore_issue"
            else read_annotations
        )
        server.tool(annotations=annotations, meta=_TOOL_META)(
            _offloaded_tool(method, limiter, anyio)
        )
    if services.research is not None:
        research_methods: tuple[Callable[..., Any], ...] = (
            implementation.start_research,
            implementation.get_research_status,
            implementation.get_research_overview,
            implementation.get_research_page,
            implementation.get_evidence_document,
        )
        for research_method in research_methods:
            # start_research may server-reroute an ordinary summary to the
            # bounded live path, so it must share the SQLite/API mutation
            # limiter with explore_issue. Status and artifact reads remain
            # independently available while that bounded call is running.
            limiter = (
                legacy_limiter
                if research_method.__name__ == "start_research"
                else research_limiter
            )
            annotations = (
                research_start_annotations
                if research_method.__name__ == "start_research"
                else read_annotations
            )
            server.tool(annotations=annotations, meta=_TOOL_META)(
                _offloaded_tool(research_method, limiter, anyio)
            )
    return server


def _offloaded_tool(
    method: Callable[..., Any], limiter: Any, anyio_module: Any
) -> Callable[..., Any]:
    """Keep a tool's public signature while running its blocking body off-loop.

    FastMCP would indent the text copy of the result, which makes it a third longer
    than the structured copy for clients that read only the text.
    """

    from mcp.types import CallToolResult, TextContent
    from pydantic_core import to_json, to_jsonable_python

    @wraps(method)
    async def invoke(*args: Any, **kwargs: Any) -> Any:
        call = partial(method, *args, **kwargs)
        result = await anyio_module.to_thread.run_sync(call, limiter=limiter)
        if not isinstance(result, dict):
            return result
        structured = to_jsonable_python(result, fallback=str)
        return CallToolResult(
            content=[TextContent(type="text", text=to_json(structured).decode())],
            structuredContent=structured,
        )

    return invoke


def run(
    services: ServiceContext,
    *,
    transport: str = "stdio",
    host: str = "127.0.0.1",
    port: int = 8000,
) -> None:
    """Run stdio locally or stateless Streamable HTTP for public deployment."""

    if transport not in {"stdio", "streamable-http"}:
        raise ValueError("transport must be stdio or streamable-http")
    create_server(services, host=host, port=port).run(transport=transport)
