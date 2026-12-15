"""Letting an MCP server ask the user a question in the middle of a tool call.

The Mermaid server does this: when a request could reasonably be drawn several
ways it calls `elicitInput` with the five candidates rather than guessing
(`servers/mermaid-mcp/src/server.js:137-167`). It only does so if the client
advertises the capability, which happens the moment a session is given an
`elicitation_callback`.

The awkward part is direction. The assistant's output is a one-way NDJSON
stream, and this needs a reply to travel the other way while `call_tool` is
still awaiting. So the question is emitted on the stream, a future is parked
here under an id, and the browser answers with an ordinary POST that resolves
it. No second protocol, no WebSocket — and closing the tab cancels the stream,
which cancels the future, which the worker already tolerates.

The same machinery carries confirmation for a destructive tool call: same park,
same POST, different event type.
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Any, Awaitable, Callable

import mcp_types as types

# Long enough for someone to read five options and choose; short enough that a
# forgotten tab does not hold an MCP session open all day.
TIMEOUT = float(__import__("os").environ.get("CHAT_ELICIT_TIMEOUT", "300"))

Emit = Callable[[dict], Awaitable[None]]


class Broker:
    def __init__(self) -> None:
        self._emitters: dict[str, Emit] = {}
        self._pending: dict[str, asyncio.Future] = {}
        self._turn_of: dict[str, str] = {}

    # -- the turn owns a channel to the browser ------------------------------

    def bind(self, turn_id: str, emit: Emit) -> None:
        self._emitters[turn_id] = emit

    def release(self, turn_id: str) -> None:
        self._emitters.pop(turn_id, None)
        for eid, owner in list(self._turn_of.items()):
            if owner == turn_id:
                future = self._pending.pop(eid, None)
                self._turn_of.pop(eid, None)
                if future and not future.done():
                    future.cancel()

    @property
    def current_turn(self) -> str | None:
        """The turn a tool call is running under, if any."""
        return next(iter(self._emitters), None)

    # -- asking --------------------------------------------------------------

    async def ask(self, turn_id: str, event: dict, timeout: float = TIMEOUT) -> dict:
        """Emit a question and wait for the browser's answer.

        Returns `{"action": ..., "content": ...}`. A timeout, an unbound turn or
        a cancelled stream all come back as "cancel", which every caller has to
        handle anyway.
        """
        emit = self._emitters.get(turn_id)
        if emit is None:
            return {"action": "cancel", "content": None}

        eid = "el_" + uuid.uuid4().hex[:10]
        future: asyncio.Future = asyncio.get_running_loop().create_future()
        self._pending[eid] = future
        self._turn_of[eid] = turn_id

        await emit({**event, "id": eid})
        try:
            return await asyncio.wait_for(future, timeout=timeout)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            return {"action": "cancel", "content": None}
        finally:
            self._pending.pop(eid, None)
            self._turn_of.pop(eid, None)

    def answer(self, eid: str, action: str, content: dict | None) -> bool:
        future = self._pending.get(eid)
        if future is None or future.done():
            return False
        if action not in ("accept", "decline", "cancel"):
            action = "cancel"
        future.set_result({"action": action, "content": content})
        return True

    # -- the MCP side --------------------------------------------------------

    async def elicit(self, server_id: str, params: Any):
        """The `elicitation_callback` a worker session is given."""
        turn = self.current_turn
        if turn is None:
            return types.ErrorData(
                code=types.INVALID_REQUEST,
                message="nobody is watching this session — no user to ask",
            )

        mode = getattr(params, "mode", "form")
        event = {
            "type": "elicit",
            "server": server_id,
            "mode": mode,
            "message": getattr(params, "message", ""),
        }
        if mode == "url":
            # We advertise both modes, so this one has to be handled rather
            # than assumed away.
            event["url"] = getattr(params, "url", "")
        else:
            schema = getattr(params, "requested_schema", None) or getattr(
                params, "requestedSchema", None
            )
            event["schema"] = _plain(schema)

        answer = await self.ask(turn, event)
        return types.ElicitResult(
            action=answer.get("action", "cancel"), content=answer.get("content")
        )

    # -- confirmation reuses all of the above --------------------------------

    async def confirm(self, turn_id: str, server: str, tool: str, arguments: dict, reason: str) -> str:
        answer = await self.ask(
            turn_id,
            {
                "type": "confirm",
                "server": server,
                "tool": tool,
                "arguments": arguments,
                "reason": reason,
            },
        )
        return answer.get("action", "cancel")


def _plain(schema: Any) -> dict:
    """A requested_schema as a plain dict, whatever shape the SDK handed over."""
    if schema is None:
        return {"type": "object", "properties": {}}
    if isinstance(schema, dict):
        return schema
    for method in ("model_dump", "dict"):
        if hasattr(schema, method):
            try:
                return getattr(schema, method)(by_alias=True, exclude_none=True)
            except TypeError:
                return getattr(schema, method)()
    return {"type": "object", "properties": {}}
