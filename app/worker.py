"""One MCP session per server, owned by a task that never hands it over.

A `ClientSession` belongs to the task that opened it. `stdio_client`,
`streamable_http_client` and `sse_client` are all async context managers wrapping
an anyio task group, so entering and leaving them has to happen in the same task.
An HTTP handler is, by construction, a different task — which is why
`mcp.client.session_group.ClientSessionGroup` is not used here: it pushes every
per-session stack onto one shared stack, so both connect and disconnect must run
wherever the group was entered.

So each server gets a worker task. It opens the session, serves calls off a
queue for as long as the app runs, and closes on shutdown. Restart is stop then
start, from any task, because the queue is the only thing anyone else touches.

Two things ride along that a plain call/response queue would not carry:

- **Elicitation.** A server can ask the *client* a question in the middle of a
  tool call (mermaid does this when a diagram type is ambiguous). The callback
  fires on this task while `call_tool` is still awaiting, so it hands the
  question to a broker and waits — the reply comes back over a separate HTTP
  request. Passing `elicitation_callback` is also what advertises the
  capability; without it the server never asks.
- **stderr.** A child process that dies at startup explains itself on stderr and
  nowhere else, so it is captured and kept for the status endpoint.
"""

from __future__ import annotations

import asyncio
import os
import pathlib
import tempfile
import time
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from typing import Any, Callable, Literal

import httpx2
import mcp_types as types
from mcp import ClientSession, StdioServerParameters
from mcp.client.sse import sse_client
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

import config
from specs import ServerSpec

CLIENT_INFO = types.Implementation(name="vertex-mcp-chat", version=config.VERSION)

# Keep only the tail: a server that fails on every request should not grow a
# buffer without limit.
STDERR_KEEP = 8000


@dataclass
class Job:
    """A unit of work for the task that owns the session.

    `list` is here rather than being read off `worker.tools` directly because
    re-listing needs the session, and the session is the worker task's alone.
    """

    kind: Literal["call", "list"] = "call"
    tool: str = ""
    arguments: dict = field(default_factory=dict)
    timeout: float | None = None
    future: asyncio.Future | None = None


def result_text(result: Any, limit: int | None = None) -> str:
    """Flatten a tool result to the text a model reads back."""
    blocks = [b.text for b in getattr(result, "content", []) if getattr(b, "text", None)]
    body = "\n".join(blocks)

    if not body:
        structured = getattr(result, "structured_content", None) or getattr(
            result, "structuredContent", None
        )
        if structured is not None:
            body = str(structured)

    if is_error(result):
        return f"ERROR: {body}"
    if limit and len(body) > limit:
        return (
            body[:limit]
            + f"\n... [{len(body) - limit:,} more characters truncated; "
            "narrow the arguments if you need the rest]"
        )
    return body


def is_error(result: Any) -> bool:
    """mcp renamed this field between 1.x and 2.x; accept either."""
    return bool(getattr(result, "is_error", None) or getattr(result, "isError", False))


def images_of(result: Any) -> list[dict]:
    """Base64 image blocks, ready for an <img> tag."""
    out = []
    for block in getattr(result, "content", []):
        if getattr(block, "type", None) == "image" and getattr(block, "data", None):
            out.append(
                {
                    "mime": getattr(block, "mimeType", None)
                    or getattr(block, "mime_type", None)
                    or "image/png",
                    "data": block.data,
                }
            )
    return out


def schema_of(tool: Any) -> dict:
    return getattr(tool, "input_schema", None) or getattr(tool, "inputSchema", {}) or {}


class McpWorker:
    """A registered server, started on demand and kept running."""

    def __init__(
        self,
        spec: ServerSpec,
        expand: Callable[[Any], Any],
        elicit: Callable[[str, Any], Any] | None = None,
        on_log: Callable[[dict], None] | None = None,
    ):
        self.spec = spec
        self._expand = expand
        self._elicit = elicit
        self._on_log = on_log

        self.tools: list[Any] = []
        self.instructions: str = ""
        self.server_info: Any = None
        self.error: str | None = None
        self.started_at: float | None = None
        self.calls = 0
        self.failures = 0
        # A worker that nobody has spoken to for a while is a child process held
        # for nothing, so the registry reaps it. `in_flight` is what keeps a
        # reap or an eviction from landing on a session mid-call.
        self.last_used: float = time.monotonic()
        self.in_flight = 0

        self._queue: asyncio.Queue | None = None
        self._task: asyncio.Task | None = None
        self._ready: asyncio.Event | None = None
        self._lock = asyncio.Lock()
        self._stderr_path: pathlib.Path | None = None
        self._stderr_file = None

    # -- state ---------------------------------------------------------------

    @property
    def running(self) -> bool:
        return bool(self._task and not self._task.done() and self.error is None)

    @property
    def idle_for(self) -> float:
        return time.monotonic() - self.last_used

    @property
    def busy(self) -> bool:
        return self.in_flight > 0

    def status(self) -> dict:
        return {
            "running": self.running,
            "error": self.error,
            "tools": len(self.tools),
            "calls": self.calls,
            "failures": self.failures,
            "idle": round(self.idle_for, 1) if self.running else None,
            "busy": self.busy,
            "uptime": round(time.monotonic() - self.started_at, 1) if self.started_at else None,
            "instructions": (self.instructions or "")[:400],
            "server_name": getattr(self.server_info, "name", "") if self.server_info else "",
        }

    def stderr_tail(self) -> str:
        if not self._stderr_path or not self._stderr_path.exists():
            return ""
        data = self._stderr_path.read_text(errors="replace")
        return data[-STDERR_KEEP:]

    # -- lifecycle -----------------------------------------------------------

    async def ensure_started(self) -> None:
        async with self._lock:
            if self._task and self._task.done():
                self._task = None  # it died; clear the corpse and start again
            if self._task is None:
                self.error = None
                self._queue = asyncio.Queue()
                self._ready = asyncio.Event()
                self._task = asyncio.create_task(self._serve(), name=f"mcp-{self.spec.id}")
                await self._ready.wait()
        if self.error:
            detail = self.stderr_tail().strip().splitlines()[-3:]
            suffix = ("\n" + "\n".join(detail)) if detail else ""
            raise RuntimeError(f"{self.spec.id} did not start: {self.error}{suffix}")

    async def _serve(self) -> None:
        try:
            async with AsyncExitStack() as stack:
                session = await self._open(stack)
                init = await session.initialize()
                self.server_info = getattr(init, "server_info", None) or getattr(
                    init, "serverInfo", None
                )
                self.instructions = getattr(init, "instructions", "") or ""
                self.tools = await self._list_tools(session)
                self.started_at = time.monotonic()
                assert self._ready is not None
                self._ready.set()

                assert self._queue is not None
                while True:
                    job = await self._queue.get()
                    if job is None:
                        break
                    await self._run_job(session, job)
        except Exception as err:
            self.error = f"{type(err).__name__}: {err}"
        finally:
            self.started_at = None
            if self._ready and not self._ready.is_set():
                self._ready.set()
            if self._stderr_file:
                try:
                    self._stderr_file.close()
                except Exception:
                    pass
                self._stderr_file = None
            self._drain()

    async def _run_job(self, session: ClientSession, job: Job) -> None:
        if job.future.cancelled():
            return
        try:
            if job.kind == "list":
                self.tools = await self._list_tools(session)
                job.future.set_result(self.tools)
                return

            self.calls += 1
            result = await session.call_tool(
                job.tool,
                job.arguments,
                read_timeout_seconds=job.timeout or self.spec.policy.call_timeout,
            )
            if is_error(result):
                self.failures += 1
            if not job.future.cancelled():
                job.future.set_result(result)
        except Exception as err:  # a failed call must not kill the session
            if job.kind == "call":
                self.failures += 1
            if not job.future.cancelled():
                job.future.set_exception(err)

    def _drain(self) -> None:
        if self._queue is None:
            return
        while not self._queue.empty():
            job = self._queue.get_nowait()
            if job is not None and not job.future.done():
                job.future.set_exception(RuntimeError(f"{self.spec.id} stopped"))

    # -- transports ----------------------------------------------------------

    async def _open(self, stack: AsyncExitStack) -> ClientSession:
        transport = self.spec.transport

        if transport.kind == "stdio":
            # expand() is called here and nowhere else: this is the one place a
            # ${VAR} reference legitimately becomes the value itself.
            env = self._expand(transport.env)
            self._stderr_path = pathlib.Path(
                tempfile.gettempdir()
            ) / f"mcp-{self.spec.id}-{os.getpid()}.log"
            self._stderr_file = open(self._stderr_path, "w+", errors="replace")
            read, write = await stack.enter_async_context(
                stdio_client(
                    StdioServerParameters(
                        command=transport.command,
                        args=[str(self._expand(a)) for a in transport.args],
                        env={**os.environ, **env},
                        cwd=transport.cwd,
                    ),
                    errlog=self._stderr_file,
                )
            )
        else:
            headers = dict(self._expand(transport.headers))
            auth = None
            if transport.auth == "google-adc":
                from auth import GoogleAdcAuth

                auth = GoogleAdcAuth(config.PROJECT)
            elif transport.auth == "bearer":
                headers["Authorization"] = f"Bearer {self._expand(transport.bearer)}"

            if transport.kind == "sse":
                # sse_client takes headers directly; streamable_http_client does not.
                read, write = await stack.enter_async_context(
                    sse_client(
                        url=transport.url,
                        headers=headers,
                        timeout=transport.timeout,
                        sse_read_timeout=transport.sse_read_timeout,
                        auth=auth,
                    )
                )
            else:
                http_client = await stack.enter_async_context(
                    create_mcp_http_client(
                        headers=headers,
                        timeout=httpx2.Timeout(
                            transport.timeout, read=transport.sse_read_timeout
                        ),
                        auth=auth,
                    )
                )
                read, write = await stack.enter_async_context(
                    streamable_http_client(
                        url=transport.url,
                        http_client=http_client,
                        terminate_on_close=transport.terminate_on_close,
                    )
                )

        return await stack.enter_async_context(
            ClientSession(
                read,
                write,
                read_timeout_seconds=self.spec.policy.call_timeout,
                elicitation_callback=self._on_elicit if self._elicit else None,
                logging_callback=self._on_logging,
                client_info=CLIENT_INFO,
            )
        )

    async def _list_tools(self, session: ClientSession) -> list[Any]:
        """Every page. Both of this repo's older clients stop at the first."""
        tools: list[Any] = []
        cursor = None
        for _ in range(50):  # a server paging forever should not hang startup
            params = types.PaginatedRequestParams(cursor=cursor) if cursor else None
            page = await session.list_tools(params=params)
            tools.extend(page.tools)
            cursor = getattr(page, "next_cursor", None) or getattr(page, "nextCursor", None)
            if not cursor:
                break
        return tools

    # -- server-initiated traffic -------------------------------------------

    async def _on_elicit(self, context, params):
        if self._elicit is None:
            return types.ErrorData(
                code=types.INVALID_REQUEST, message="this client cannot ask the user"
            )
        try:
            return await self._elicit(self.spec.id, params)
        except Exception as err:
            return types.ErrorData(code=types.INTERNAL_ERROR, message=str(err))

    async def _on_logging(self, params) -> None:
        if self._on_log:
            self._on_log(
                {
                    "type": "log",
                    "server": self.spec.id,
                    "level": getattr(params, "level", "info"),
                    "text": str(getattr(params, "data", "")),
                }
            )

    # -- calling -------------------------------------------------------------

    async def _submit(self, job: Job):
        await self.ensure_started()
        assert self._queue is not None
        self.last_used = time.monotonic()
        self.in_flight += 1
        try:
            await self._queue.put(job)
            return await job.future
        finally:
            self.in_flight -= 1
            self.last_used = time.monotonic()

    async def call(self, tool: str, arguments: dict | None = None, timeout: float | None = None):
        future: asyncio.Future = asyncio.get_running_loop().create_future()
        return await self._submit(
            Job(kind="call", tool=tool, arguments=arguments or {}, timeout=timeout, future=future)
        )

    async def refresh_tools(self) -> list[Any]:
        """Re-read the tool list without restarting.

        Goes through the queue rather than touching the session directly,
        because the session belongs to the worker task.
        """
        future: asyncio.Future = asyncio.get_running_loop().create_future()
        return await self._submit(Job(kind="list", future=future))

    async def stop(self, timeout: float = 10.0) -> None:
        if self._task is None:
            return
        task = self._task
        if self._queue is not None:
            await self._queue.put(None)
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=timeout)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            task.cancel()
        except Exception:
            pass
        self._task = None
        self.tools = []
        self.started_at = None

    async def restart(self) -> None:
        await self.stop()
        self.error = None
        await self.ensure_started()
