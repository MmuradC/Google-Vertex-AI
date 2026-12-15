#!/usr/bin/env python3
"""The chat app: pick a Vertex AI model, give it MCP servers, talk to it.

    servers/sql-report-mcp/.venv/bin/python app/server.py

Serves one page on http://127.0.0.1:8700.

It binds to loopback and refuses a Host header it does not recognise. That
matters for the same reason it does in the MCP servers beside it: loopback is
not by itself protection — any page in a browser can POST to 127.0.0.1 — and
this process reads whatever the invoking Google credentials, and every MCP
server you enable, can reach.
"""

from __future__ import annotations

import asyncio
import json
import pathlib
import sys
from contextlib import asynccontextmanager

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import uvicorn  # noqa: E402
from starlette.applications import Starlette  # noqa: E402
from starlette.concurrency import run_in_threadpool  # noqa: E402
from starlette.middleware import Middleware  # noqa: E402
from starlette.middleware.trustedhost import TrustedHostMiddleware  # noqa: E402
from starlette.requests import Request  # noqa: E402
from starlette.responses import (  # noqa: E402
    FileResponse,
    HTMLResponse,
    JSONResponse,
    StreamingResponse,
)
from starlette.routing import Mount, Route  # noqa: E402
from starlette.staticfiles import StaticFiles  # noqa: E402

import catalog  # noqa: E402
import chat  # noqa: E402
import checks  # noqa: E402
import config  # noqa: E402
import models  # noqa: E402
import specs  # noqa: E402
from elicitation import Broker  # noqa: E402
from env import EnvResolver  # noqa: E402
from registry import Registry  # noqa: E402
from worker import images_of, is_error, result_text  # noqa: E402

HERE = pathlib.Path(__file__).resolve().parent
STATIC = HERE / "static"

env = EnvResolver(config.ENV_FILE)
broker = Broker()
registry = Registry(env, elicit=broker.elicit)

# One cancel flag per in-flight turn, so Stop can reach a running loop.
_cancels: dict[str, asyncio.Event] = {}


# ---------------------------------------------------------------------------
# Plumbing
# ---------------------------------------------------------------------------


class RevalidatedStatic(StaticFiles):
    """Static files the browser must check before reusing.

    Without this, `app.js` and `style.css` sit in the browser cache with no
    Cache-Control at all and get reused on heuristic grounds — so an edit to the
    page appears not to have happened until a hard reload. `no-cache` does not
    mean "do not store", it means "revalidate first", and the ETag makes that a
    304 rather than a re-download.
    """

    def file_response(self, *args, **kwargs):
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        return response


def encode(event: dict) -> bytes:
    """One JSON object per line. ensure_ascii=False keeps user text intact."""
    return (json.dumps(env.redact_event(event), ensure_ascii=False, default=str) + "\n").encode()


def ndjson(source):
    """Stream an async generator of events as newline-delimited JSON."""

    async def body():
        try:
            async for event in source:
                yield encode(event)
        except asyncio.CancelledError:  # the browser went away
            raise
        except Exception as err:
            yield encode({"type": "fatal", "message": f"{type(err).__name__}: {err}"})

    return StreamingResponse(
        body(),
        media_type="application/x-ndjson",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


def safe_file(directory: pathlib.Path, name: str, suffixes: tuple[str, ...]) -> pathlib.Path:
    """Resolve `name` inside `directory`, refusing anything that escapes."""
    candidate = (directory / name).resolve()
    if not candidate.is_relative_to(directory.resolve()):
        raise ValueError("path outside the allowed directory")
    if candidate.suffix.lower() not in suffixes:
        raise ValueError(f"only {', '.join(suffixes)} files are served here")
    if not candidate.is_file():
        raise FileNotFoundError(name)
    return candidate


async def json_body(request: Request) -> dict:
    try:
        payload = await request.json()
    except Exception:
        return {}
    return payload if isinstance(payload, dict) else {}


def fail(message: str, status: int = 400) -> JSONResponse:
    return JSONResponse({"error": env.redact(str(message))}, status_code=status)


def ok(payload: dict) -> JSONResponse:
    return JSONResponse(env.redact_event(payload))


# ---------------------------------------------------------------------------
# Page and settings
# ---------------------------------------------------------------------------


def _asset_version() -> str:
    """A token that changes whenever the page's assets change."""
    stamps = []
    for name in ("app.js", "style.css"):
        path = STATIC / name
        stamps.append(str(int(path.stat().st_mtime)) if path.exists() else "0")
    return "-".join(stamps)


async def index(request: Request):
    """The page, with its assets version-stamped.

    `Cache-Control: no-cache` on the static mount already asks the browser to
    revalidate — but a browser that cached `app.js` *before* that header existed
    keeps serving the old copy on heuristic freshness, which makes an edit look
    like it did nothing. A changing query string sidesteps the cache entirely,
    so this cannot happen again and nobody has to know to hard-reload.
    """
    version = _asset_version()
    html = (STATIC / "index.html").read_text()
    for name in ("app.js", "style.css"):
        html = html.replace(f"/static/{name}", f"/static/{name}?v={version}")
    return HTMLResponse(html, headers={"Cache-Control": "no-store"})


async def api_config(request: Request):
    return ok(
        {
            "version": config.VERSION,
            "project": config.PROJECT,
            "location": config.LOCATION,
            "claude_region": config.CLAUDE_REGION,
            "workspace": str(config.WORKSPACE),
            "categories": catalog.CATEGORY_LABELS,
            "commands": sorted(specs.COMMANDS),
            "env_names": env.names,
            "env_file": str(config.ENV_FILE),
            "max_turns": config.MAX_TURNS,
        }
    )


async def health(request: Request):
    return ok({"status": "ok", "version": config.VERSION})


async def api_status(request: Request):
    # In a worker thread, not the event loop: the checks shell out to a
    # subprocess and drive two SDKs that start their own loop.
    deep = request.query_params.get("deep") == "1"
    report = await run_in_threadpool(checks.report, env, registry, deep=deep)
    return ok(report)


async def api_env_reload(request: Request):
    env.reload()
    return ok({"names": env.names, "warning": env.insecure_mode()})


MERMAID_JS = (
    config.SERVERS / "mermaid-mcp" / "node_modules" / "mermaid" / "dist" / "mermaid.min.js"
)


async def api_mermaid_js(request: Request):
    """Mermaid.js for the browser, out of the renderer server's own node_modules.

    The chat renders ```mermaid blocks itself rather than asking the MCP server
    for a PNG: this is display, not a tool call, so it should not depend on that
    server being enabled, and an SVG drawn in the page stays selectable and
    sharp. Served from disk instead of vendored into the repo, and from a CDN
    not at all — nothing else in this app loads from another host.
    """
    if not MERMAID_JS.is_file():
        return fail(
            "mermaid.js is not installed — run `npm install` in servers/mermaid-mcp", 404
        )
    return FileResponse(
        MERMAID_JS,
        media_type="text/javascript",
        headers={"Cache-Control": "public, max-age=86400"},
    )


async def api_tutorial(request: Request):
    """TUTORIAL.md, so the guide in the app and the one in the repo cannot drift."""
    path = config.ROOT / "TUTORIAL.md"
    if not path.exists():
        return fail("TUTORIAL.md is missing", 404)
    return ok({"markdown": path.read_text()})


# ---------------------------------------------------------------------------
# Servers
# ---------------------------------------------------------------------------


async def api_servers(request: Request):
    return ok({"servers": registry.status(), "running": registry.running_count()})


async def api_server_add(request: Request):
    try:
        spec = await registry.add(await json_body(request))
    except specs.SpecError as err:
        return fail(str(err))
    return ok({"server": spec.to_dict()})


async def api_server_update(request: Request):
    sid = request.path_params["sid"]
    try:
        spec = await registry.update(sid, await json_body(request))
    except KeyError:
        return fail(f"no server {sid}", 404)
    except specs.SpecError as err:
        return fail(str(err))
    return ok({"server": spec.to_dict()})


async def api_server_delete(request: Request):
    sid = request.path_params["sid"]
    try:
        await registry.remove(sid)
    except KeyError:
        return fail(f"no server {sid}", 404)
    except specs.SpecError as err:
        return fail(str(err), 409)
    return ok({"removed": sid})


async def api_server_enable(request: Request):
    sid = request.path_params["sid"]
    body = await json_body(request)
    try:
        spec = await registry.set_enabled(sid, bool(body.get("enabled", True)))
    except KeyError:
        return fail(f"no server {sid}", 404)
    except specs.SpecError as err:
        return fail(str(err))
    return ok({"server": spec.to_dict()})


async def api_server_restart(request: Request):
    sid = request.path_params["sid"]
    try:
        await registry.restart(sid)
    except KeyError:
        return fail(f"no server {sid}", 404)
    except Exception as err:
        return fail(str(err), 502)
    return ok({"restarted": sid, "state": registry.worker(sid).status()})


async def api_server_tools(request: Request):
    sid = request.path_params["sid"]
    refresh = request.query_params.get("refresh") == "1"
    try:
        refs = await registry.tools_of(sid, refresh=refresh)
    except KeyError:
        return fail(f"no server {sid}", 404)
    except Exception as err:
        return fail(str(err), 502)
    return ok(
        {
            "server": sid,
            "tools": [
                {
                    "name": r.tool,
                    "qualified": r.qualified,
                    "description": r.description,
                    "schema": r.schema,
                    "destructive": r.destructive,
                    "read_only": r.read_only,
                }
                for r in refs
            ],
        }
    )


async def api_server_call(request: Request):
    """A single tool call with no model involved — for checking a server works."""
    sid = request.path_params["sid"]
    body = await json_body(request)
    tool = (body.get("tool") or "").strip()
    if not tool:
        return fail("tool is required")
    try:
        refs = await registry.tools_of(sid)
        ref = next((r for r in refs if r.tool == tool), None)
        if ref is None:
            return fail(f"{sid} has no tool {tool}", 404)
        raw = await registry.call(ref, body.get("arguments") or {})
    except KeyError:
        return fail(f"no server {sid}", 404)
    except Exception as err:
        return fail(f"{type(err).__name__}: {err}", 502)
    return ok(
        {
            "text": result_text(raw, limit=registry.spec(sid).policy.max_result_chars),
            "error": is_error(raw),
            "images": images_of(raw),
        }
    )


# ---------------------------------------------------------------------------
# Models and chat
# ---------------------------------------------------------------------------


async def api_models(request: Request):
    return ok(await models.catalogue())


async def api_conversations(request: Request):
    return ok({"conversations": chat.Conversation.listing()})


async def api_conversation(request: Request):
    cid = request.path_params["cid"]
    try:
        conversation = chat.Conversation.load(cid)
    except KeyError:
        return fail("no such conversation", 404)
    return ok(
        {
            "id": conversation.id,
            "title": conversation.title,
            "turns": conversation.turns,
            "updated": conversation.updated,
        }
    )


async def api_conversation_delete(request: Request):
    cid = request.path_params["cid"]
    path = config.CONVERSATIONS / f"{cid}.json"
    if not path.is_file() or not path.resolve().is_relative_to(config.CONVERSATIONS.resolve()):
        return fail("no such conversation", 404)
    path.unlink()
    return ok({"removed": cid})


async def api_chat(request: Request):
    body = await json_body(request)
    prompt = (body.get("prompt") or "").strip()
    if not prompt:
        return fail("a prompt is required")

    cid = body.get("conversation")
    if cid:
        try:
            conversation = chat.Conversation.load(cid)
        except KeyError:
            return fail("no such conversation", 404)
    else:
        conversation = chat.Conversation()

    provider = body.get("provider") or "gemini"
    if provider not in models.PROVIDERS:
        return fail(f"provider must be one of {', '.join(models.PROVIDERS)}")

    cancel = asyncio.Event()
    _cancels[conversation.id] = cancel

    async def stream():
        try:
            async for event in chat.run_turn(
                conversation,
                prompt,
                provider,
                (body.get("model") or "").strip(),
                registry,
                broker,
                cancel,
            ):
                yield event
        finally:
            _cancels.pop(conversation.id, None)

    return ndjson(stream())


async def api_chat_stop(request: Request):
    cid = request.path_params["cid"]
    event = _cancels.get(cid)
    if event is None:
        return fail("that conversation is not running", 404)
    event.set()
    return ok({"stopping": cid})


async def api_elicit(request: Request):
    """The reply half of an elicitation or a confirmation."""
    body = await json_body(request)
    eid = (body.get("id") or "").strip()
    if not eid:
        return fail("id is required")
    delivered = broker.answer(eid, body.get("action") or "cancel", body.get("content"))
    if not delivered:
        return fail("nothing is waiting on that id — it may have timed out", 409)
    return ok({"answered": eid})


# ---------------------------------------------------------------------------
# Files produced by tools
# ---------------------------------------------------------------------------

SERVED = (".png", ".svg", ".xlsx", ".pdf", ".csv", ".md", ".txt", ".json")


async def api_files(request: Request):
    files = []
    for path in sorted(
        config.WORKSPACE.rglob("*"), key=lambda p: p.stat().st_mtime if p.exists() else 0,
        reverse=True,
    ):
        if path.is_file() and path.suffix.lower() in SERVED:
            files.append(
                {
                    "name": str(path.relative_to(config.WORKSPACE)),
                    "kb": round(path.stat().st_size / 1024, 1),
                    "mtime": path.stat().st_mtime,
                }
            )
        if len(files) >= 200:
            break
    return ok({"workspace": str(config.WORKSPACE), "files": files})


async def api_file(request: Request):
    try:
        path = safe_file(config.WORKSPACE, request.path_params["name"], SERVED)
    except FileNotFoundError:
        return fail("no such file", 404)
    except ValueError as err:
        return fail(str(err), 400)
    media = {
        ".png": "image/png",
        ".svg": "image/svg+xml",
        ".pdf": "application/pdf",
        ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    }.get(path.suffix.lower(), "text/plain; charset=utf-8")
    return FileResponse(path, media_type=media, filename=path.name)


# ---------------------------------------------------------------------------
# App
# ---------------------------------------------------------------------------


async def reaper():
    """Stop MCP servers nobody is using, so idle ones do not hold a process."""
    while True:
        await asyncio.sleep(config.REAP_EVERY)
        try:
            stopped = await registry.reap_idle(config.IDLE_TIMEOUT)
            if stopped:
                print(f"  reaped idle: {', '.join(stopped)}", flush=True)
        except Exception as err:  # a reap failing must not end the loop
            print(f"  ! reaper: {type(err).__name__}: {err}", flush=True)


@asynccontextmanager
async def lifespan(app):
    config.ensure_dirs()
    warning = env.insecure_mode()
    if warning:
        print(f"  ! {warning}", flush=True)
    task = asyncio.create_task(reaper(), name="mcp-reaper")
    yield
    task.cancel()
    await registry.shutdown()


routes = [
    Route("/", index),
    Route("/health", health),
    Route("/api/config", api_config),
    Route("/api/status", api_status),
    Route("/api/env/reload", api_env_reload, methods=["POST"]),
    Route("/api/tutorial", api_tutorial),
    Route("/vendor/mermaid.min.js", api_mermaid_js),
    Route("/api/servers", api_servers),
    Route("/api/servers", api_server_add, methods=["POST"]),
    Route("/api/servers/{sid}", api_server_update, methods=["PATCH"]),
    Route("/api/servers/{sid}", api_server_delete, methods=["DELETE"]),
    Route("/api/servers/{sid}/enable", api_server_enable, methods=["POST"]),
    Route("/api/servers/{sid}/restart", api_server_restart, methods=["POST"]),
    Route("/api/servers/{sid}/tools", api_server_tools),
    Route("/api/servers/{sid}/call", api_server_call, methods=["POST"]),
    Route("/api/models", api_models),
    Route("/api/conversations", api_conversations),
    Route("/api/conversations/{cid}", api_conversation),
    Route("/api/conversations/{cid}", api_conversation_delete, methods=["DELETE"]),
    Route("/api/chat", api_chat, methods=["POST"]),
    Route("/api/chat/{cid}/stop", api_chat_stop, methods=["POST"]),
    Route("/api/elicit", api_elicit, methods=["POST"]),
    Route("/api/files", api_files),
    Route("/api/files/{name:path}", api_file),
    Mount("/static", RevalidatedStatic(directory=str(STATIC)), name="static"),
]

app = Starlette(
    routes=routes,
    lifespan=lifespan,
    middleware=[Middleware(TrustedHostMiddleware, allowed_hosts=config.ALLOWED_HOSTS)],
)


def main() -> int:
    config.ensure_dirs()
    print(f"\n  Vertex AI MCP chat  →  http://{config.HOST}:{config.PORT}\n", flush=True)
    print(f"  project     {config.PROJECT} ({config.LOCATION})", flush=True)
    print(f"  workspace   {config.WORKSPACE}", flush=True)
    print(f"  servers     {len(registry.specs())} registered\n", flush=True)
    uvicorn.run(app, host=config.HOST, port=config.PORT, log_level="warning")
    return 0


if __name__ == "__main__":
    sys.exit(main())
