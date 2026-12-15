"""One turn of conversation: the model, its tools, and the loop between them.

The loop is the one in `servers/sql-report-mcp/clients/report_agent.py:326-360`
and `examples/migration-assistant/assistant.py:169-226`, with three things those
two do not have to deal with:

- tools from many servers at once, so names are namespaced and dispatch goes
  through an index rather than a single session;
- a user watching, so every stage is yielded as an event instead of printed, and
  a destructive call can be stopped to ask them first;
- a conversation that continues, so the transcript is provider-neutral and
  persisted rather than living inside the model client.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from typing import AsyncIterator

import config
import models
from elicitation import Broker
from models.base import SYSTEM, ToolResult, ToolSpec
from registry import Registry, ToolRef
from worker import images_of, is_error, result_text

# Names that read as changing something, for servers that set no annotations —
# which is both of this repo's original two.
DESTRUCTIVE_NAME = re.compile(
    r"^(delete|remove|drop|write|move|rename|push|merge|truncate|execute|run_warehouse|create_pull)",
    re.I,
)

FILE_MENTION = re.compile(r"([\w./-]+\.(?:png|svg|xlsx|pdf|csv|md|json))")


def hint_for(message: str) -> str:
    """The one-line fix for failures worth pre-empting."""
    low = message.lower()
    if "default credentials" in low or "credentials were not found" in low:
        return "run `gcloud auth application-default login` in a terminal, then try again"
    if "permission" in low and "denied" in low:
        return "the signed-in account cannot reach this — check GOOGLE_CLOUD_PROJECT and its IAM roles"
    if "resource_exhausted" in low or "quota exceeded" in low:
        base = ""
        if "base model:" in low:
            base = message.split("base model:", 1)[1].split(".")[0].strip()
        return (
            f"this project has no quota for {base or 'that base model'}. Open Vertex AI "
            "→ Model Garden, enable the model, then request quota for "
            "global_online_prediction_requests_per_base_model"
        )
    if "was not found" in low or ("not found" in low and "model" in low):
        return (
            "that model is not served from this region — Claude on Vertex lives in "
            "`global`, so set CLAUDE_VERTEX_REGION=global"
        )
    if "quota project" in low:
        return f"run `gcloud auth application-default set-quota-project {__import__('config').PROJECT}`"
    if "temperature" in low or "top_p" in low:
        return "this model rejects sampling parameters; that is a bug in the adapter, not your request"
    if "schema_embeddings" in low:
        return "the RAG index is missing — ask the sql-report server to build_schema_index"
    if "connection refused" in low:
        return "nothing is listening on that address"
    return ""


def needs_confirmation(ref: ToolRef, confirm_mode: str) -> str:
    """Why this call should be confirmed, or "" if it should not."""
    if confirm_mode == "never":
        return ""
    if confirm_mode == "always":
        return "this server is set to confirm every call"
    if ref.destructive:
        return "the tool declares itself destructive"
    if ref.read_only:
        return ""
    if DESTRUCTIVE_NAME.match(ref.tool):
        return "the tool's name suggests it changes something"
    return ""


class Conversation:
    """Turns, on disk, in a form no provider owns."""

    def __init__(self, cid: str | None = None, title: str = ""):
        self.id = cid or "c_" + uuid.uuid4().hex[:10]
        self.title = title
        self.turns: list[dict] = []
        self.created = time.time()
        self.updated = time.time()

    # -- persistence ---------------------------------------------------------

    @property
    def path(self):
        return config.CONVERSATIONS / f"{self.id}.json"

    def save(self) -> None:
        config.CONVERSATIONS.mkdir(parents=True, exist_ok=True)
        self.updated = time.time()
        self.path.write_text(
            json.dumps(
                {
                    "id": self.id,
                    "title": self.title,
                    "created": self.created,
                    "updated": self.updated,
                    "turns": self.turns,
                },
                ensure_ascii=False,
                indent=2,
                default=str,
            )
        )

    @classmethod
    def load(cls, cid: str) -> "Conversation":
        path = config.CONVERSATIONS / f"{cid}.json"
        if not path.exists():
            raise KeyError(cid)
        raw = json.loads(path.read_text())
        conversation = cls(raw["id"], raw.get("title", ""))
        conversation.turns = raw.get("turns", [])
        conversation.created = raw.get("created", time.time())
        conversation.updated = raw.get("updated", time.time())
        return conversation

    @staticmethod
    def listing() -> list[dict]:
        config.CONVERSATIONS.mkdir(parents=True, exist_ok=True)
        out = []
        for path in config.CONVERSATIONS.glob("c_*.json"):
            try:
                raw = json.loads(path.read_text())
            except (json.JSONDecodeError, OSError):
                continue
            out.append(
                {
                    "id": raw.get("id", path.stem),
                    "title": raw.get("title", ""),
                    "updated": raw.get("updated", 0),
                    "turns": len(raw.get("turns", [])),
                }
            )
        return sorted(out, key=lambda c: c["updated"], reverse=True)


async def run_turn(
    conversation: Conversation,
    prompt: str,
    provider: str,
    model: str,
    registry: Registry,
    broker: Broker,
    cancel: asyncio.Event,
) -> AsyncIterator[dict]:
    """Run one user message to a final answer, yielding events as it goes."""
    started = time.monotonic()
    turn_id = "t_" + uuid.uuid4().hex[:10]

    queue: asyncio.Queue = asyncio.Queue()

    async def emit(event: dict) -> None:
        await queue.put(event)

    broker.bind(turn_id, emit)
    try:
        async for event in _drive(
            conversation, prompt, provider, model, registry, broker,
            cancel, turn_id, started, queue,
        ):
            yield event
    finally:
        broker.release(turn_id)


async def _drain(queue: asyncio.Queue) -> list[dict]:
    out = []
    while not queue.empty():
        out.append(queue.get_nowait())
    return out


async def _pump(task: asyncio.Task, queue: asyncio.Queue):
    """Yield whatever lands on the queue until `task` finishes.

    Anything that has to reach the browser *while* the turn is blocked goes
    through here. That is not a nicety: a confirmation or an elicitation is a
    question whose answer arrives over a separate HTTP request, so if the event
    only left the process after the await returned, the turn would be waiting
    for a reply to a question nobody had been shown. It timed out every time.
    """
    while not task.done():
        await asyncio.wait({task}, timeout=0.05)
        for event in await _drain(queue):
            yield event
    for event in await _drain(queue):
        yield event


async def _drive(
    conversation, prompt, provider, model, registry, broker, cancel,
    turn_id, started, queue,
) -> AsyncIterator[dict]:
    refs, index, problems = await registry.active_tools()
    for problem in problems:
        yield {
            "type": "log",
            "level": "warning",
            "server": problem["server"],
            "text": f"not available this turn: {problem['error']}",
        }

    try:
        adapter = models.build(provider, model)
    except Exception as err:
        message = f"{type(err).__name__}: {err}"
        yield {"type": "fatal", "message": message, "hint": hint_for(message)}
        return

    adapter.configure(
        [ToolSpec(name=r.qualified, description=r.description, schema=r.schema) for r in refs],
        SYSTEM,
    )

    conversation.turns.append({"role": "user", "text": prompt})
    if not conversation.title:
        conversation.title = prompt[:80]
    adapter.load(conversation.turns)

    yield {
        "type": "start",
        "turn": turn_id,
        "conversation": conversation.id,
        "provider": adapter.provider,
        "model": adapter.model,
        "tools": len(refs),
        "servers": sorted({r.server for r in refs}),
    }

    previous_signature = ""
    repeats = 0

    for step in range(1, config.MAX_TURNS + 1):
        if cancel.is_set():
            yield {"type": "answer", "text": "(stopped)", "turns": step, "seconds": 0}
            return

        chunks: list[str] = []

        async def on_text(text: str) -> None:
            chunks.append(text)
            await queue.put({"type": "delta", "text": text})

        task = asyncio.create_task(adapter.step(on_text=on_text))
        # Stream whatever the model emits while it is still emitting.
        async for event in _pump(task, queue):
            yield event

        try:
            reply = task.result()
        except Exception as err:
            message = f"{type(err).__name__}: {err}"
            yield {"type": "fatal", "message": message, "hint": hint_for(message)}
            return

        if not reply.calls:
            conversation.turns.append({"role": "assistant", "text": reply.text})
            conversation.save()
            yield {
                "type": "answer",
                "text": reply.text or "(the model returned no text)",
                "turns": step,
                "seconds": round(time.monotonic() - started, 1),
                "usage": reply.usage,
            }
            return

        conversation.turns.append(
            {
                "role": "assistant",
                "text": reply.text,
                "calls": [
                    {"id": c.id, "name": c.name, "arguments": c.arguments} for c in reply.calls
                ],
            }
        )

        results: list[ToolResult] = []
        for call in reply.calls:
            ref = index.get(call.name)
            if ref is None:
                results.append(
                    ToolResult(
                        call.id, call.name,
                        f"ERROR: there is no tool called {call.name}. "
                        f"Available: {', '.join(sorted(index)[:40])}",
                        is_error=True,
                    )
                )
                yield {
                    "type": "result", "id": call.id, "name": call.name,
                    "text": "unknown tool", "error": True,
                }
                continue

            spec = registry.spec(ref.server)
            yield {
                "type": "call",
                "id": call.id,
                "turn": step,
                "server": ref.server,
                "tool": ref.tool,
                "name": call.name,
                "arguments": call.arguments,
            }

            reason = needs_confirmation(ref, spec.policy.confirm)
            if reason:
                asking = asyncio.create_task(
                    broker.confirm(turn_id, ref.server, ref.tool, call.arguments, reason)
                )
                # The card has to reach the browser before the answer can.
                async for event in _pump(asking, queue):
                    yield event
                action = asking.result()
                if action != "accept":
                    body = "The user declined this tool call."
                    results.append(ToolResult(call.id, call.name, body, is_error=True))
                    yield {
                        "type": "result", "id": call.id, "name": call.name,
                        "text": body, "error": True, "declined": True,
                    }
                    continue

            signature = f"{call.name}:{json.dumps(call.arguments, sort_keys=True, default=str)}"
            if signature == previous_signature:
                # Async tools return RUNNING and the model re-polls instantly,
                # burning every step. Back off on its behalf.
                delay = min(2**repeats, 15)
                repeats += 1
                yield {"type": "log", "level": "info", "server": ref.server,
                       "text": f"same call again — waiting {delay}s"}
                await asyncio.sleep(delay)
            else:
                previous_signature, repeats = signature, 0

            call_started = time.monotonic()
            running = asyncio.create_task(registry.call(ref, call.arguments))
            # A server can ask the user a question in the middle of this call —
            # mermaid does, when a diagram type is ambiguous — so the queue has
            # to keep draining while the call is in flight.
            async for event in _pump(running, queue):
                yield event
            try:
                raw = running.result()
                body = result_text(raw, limit=spec.policy.max_result_chars)
                failed = is_error(raw)
                images = images_of(raw)
            except Exception as err:
                body = f"ERROR: {type(err).__name__}: {err}"
                failed, images = True, []
                raw = None

            files = sorted(set(FILE_MENTION.findall(body)))
            results.append(
                ToolResult(call.id, call.name, body, is_error=failed, images=images)
            )
            yield {
                "type": "result",
                "id": call.id,
                "name": call.name,
                "server": ref.server,
                "text": body,
                "error": failed,
                "images": images,
                "files": [f.rsplit("/", 1)[-1] for f in files],
                "ms": int((time.monotonic() - call_started) * 1000),
            }

        conversation.turns.append(
            {
                "role": "tool",
                "results": [
                    {
                        "call_id": r.call_id,
                        "name": r.name,
                        "text": r.text,
                        "is_error": r.is_error,
                    }
                    for r in results
                ],
            }
        )
        conversation.save()
        adapter.record(results)

    yield {
        "type": "answer",
        "text": f"(stopped after {config.MAX_TURNS} steps without finishing)",
        "turns": config.MAX_TURNS,
        "seconds": round(time.monotonic() - started, 1),
    }
