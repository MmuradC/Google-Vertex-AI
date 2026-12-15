"""The set of MCP servers this app knows about, and their running state.

Built-in specs come from `catalog.py`; user specs and any change made to a
built-in are stored in `app/data/servers.json`. Only the difference is stored
for a built-in, so upgrading the catalogue is not shadowed by a stale copy.

Tool names are namespaced `server__tool` on the way out to a model. Without it,
two servers exposing `list_charts` and `list_reports` style names collide — the
older client in `examples/migration-assistant` raises on exactly that, which is
fine for three fixed servers and not for a dozen the user picks.
"""

from __future__ import annotations

import asyncio
import json
import os
import pathlib
import re
from dataclasses import dataclass
from typing import Any, Callable

import catalog
import config
import specs
from env import EnvResolver
from worker import McpWorker, is_error, schema_of

# Gemini allows [a-zA-Z0-9_.-], Anthropic allows [a-zA-Z0-9_-] and caps at 128.
# `__` satisfies both; 64 is the safe length.
SEPARATOR = "__"
NAME_LIMIT = 64
UNSAFE = re.compile(r"[^A-Za-z0-9_-]")


@dataclass
class ToolRef:
    """One tool as the model sees it, and where it actually came from."""

    qualified: str
    server: str
    tool: str
    description: str
    schema: dict
    annotations: Any = None

    @property
    def destructive(self) -> bool:
        hint = getattr(self.annotations, "destructive_hint", None)
        return bool(hint)

    @property
    def read_only(self) -> bool:
        return bool(getattr(self.annotations, "read_only_hint", None))


def qualify(server_id: str, tool: str) -> str:
    name = f"{UNSAFE.sub('_', server_id)}{SEPARATOR}{UNSAFE.sub('_', tool)}"
    if len(name) <= NAME_LIMIT:
        return name
    # Keep the server prefix legible and trim the tool.
    keep = NAME_LIMIT - len(server_id) - len(SEPARATOR)
    return f"{UNSAFE.sub('_', server_id)}{SEPARATOR}{UNSAFE.sub('_', tool)[:keep]}"


class Registry:
    def __init__(self, env: EnvResolver, elicit=None, on_log: Callable[[dict], None] | None = None):
        self.env = env
        self._elicit = elicit
        self._on_log = on_log
        self._builtin = {spec.id: spec for spec in catalog.builtin()}
        self._user: dict[str, specs.ServerSpec] = {}
        self._overrides: dict[str, dict] = {}
        self._workers: dict[str, McpWorker] = {}
        self._lock = asyncio.Lock()
        self._load()

    # -- persistence ---------------------------------------------------------

    def _load(self) -> None:
        path = config.SERVERS_FILE
        if not path.exists():
            return
        try:
            stored = json.loads(path.read_text())
        except (json.JSONDecodeError, OSError):
            return
        for raw in stored.get("servers", []):
            try:
                spec = specs.from_dict(raw, source="user")
                self._user[spec.id] = spec
            except specs.SpecError:
                continue
        overrides = stored.get("overrides", {})
        if isinstance(overrides, dict):
            self._overrides = {k: v for k, v in overrides.items() if isinstance(v, dict)}

    def _save(self) -> None:
        config.DATA.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": 1,
            "servers": [s.to_dict() for s in self._user.values()],
            "overrides": self._overrides,
        }
        temporary = config.SERVERS_FILE.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(payload, indent=2))
        os.replace(temporary, config.SERVERS_FILE)

    # -- the merged view -----------------------------------------------------

    def specs(self) -> list[specs.ServerSpec]:
        out = []
        for sid, base in self._builtin.items():
            patch = self._overrides.get(sid)
            out.append(specs.merge(base, patch) if patch else base)
        out.extend(self._user.values())
        return out

    def spec(self, sid: str) -> specs.ServerSpec:
        for item in self.specs():
            if item.id == sid:
                return item
        raise KeyError(sid)

    def worker(self, sid: str) -> McpWorker:
        spec = self.spec(sid)
        existing = self._workers.get(sid)
        # A spec edited since the worker started must not keep the old one.
        if existing is not None and existing.spec.to_dict() == spec.to_dict():
            return existing
        worker = McpWorker(
            spec,
            expand=self.env.expand,
            elicit=self._elicit,
            on_log=self._on_log,
        )
        self._workers[sid] = worker
        return worker

    # -- mutation ------------------------------------------------------------

    async def add(self, raw: dict) -> specs.ServerSpec:
        spec = specs.from_dict(raw, source="user")
        if any(item.id == spec.id for item in self.specs()):
            raise specs.SpecError(f"a server with id {spec.id!r} already exists")
        specs.validate(spec)
        async with self._lock:
            self._user[spec.id] = spec
            self._save()
        return spec

    async def update(self, sid: str, patch: dict) -> specs.ServerSpec:
        base = self.spec(sid)
        merged = specs.merge(base, patch)
        specs.validate(merged, trusted=(base.source == "builtin"))

        async with self._lock:
            if base.source == "builtin":
                stored = dict(self._overrides.get(sid, {}))
                for key, value in patch.items():
                    if key in ("transport", "policy") and isinstance(value, dict):
                        stored[key] = {**stored.get(key, {}), **value}
                    elif key not in ("id", "source"):
                        stored[key] = value
                self._overrides[sid] = stored
            else:
                self._user[sid] = merged
            self._save()

        # A running worker is holding the old spec.
        if sid in self._workers:
            await self._workers[sid].stop()
            self._workers.pop(sid, None)
        return merged

    async def remove(self, sid: str) -> None:
        spec = self.spec(sid)
        if spec.source == "builtin":
            raise specs.SpecError(
                f"{sid} is part of the catalogue and cannot be deleted — disable it instead"
            )
        worker = self._workers.pop(sid, None)
        if worker:
            await worker.stop()
        async with self._lock:
            self._user.pop(sid, None)
            self._overrides.pop(sid, None)
            self._save()

    async def set_enabled(self, sid: str, on: bool) -> specs.ServerSpec:
        spec = await self.update(sid, {"enabled": bool(on)})
        if not on:
            worker = self._workers.pop(sid, None)
            if worker:
                await worker.stop()
        return spec

    async def restart(self, sid: str) -> None:
        await self.worker(sid).restart()

    # -- running -------------------------------------------------------------

    def running_count(self) -> int:
        return sum(1 for w in self._workers.values() if w.running)

    async def start(self, sid: str) -> McpWorker:
        worker = self.worker(sid)
        missing = self.env.missing(self.spec(sid).secret_refs())
        if missing:
            raise RuntimeError(f"{sid} needs {', '.join(missing)} in your .env file")
        if not worker.running:
            await self._make_room(sid)
        await worker.ensure_started()
        return worker

    async def _make_room(self, incoming: str) -> None:
        """Get under the running cap by evicting whatever has been idle longest.

        The cap used to be a refusal, which turned out to be the wrong shape:
        opening the tool list of a dozen catalogue entries starts a dozen
        servers, none of which is doing anything, and after that nothing else
        could start at all. A worker costs a child process, not a session — the
        next call transparently restarts it, which the crash-recovery path
        already relies on. So the cap evicts rather than refuses, and only
        refuses when every running server is genuinely mid-call.
        """
        idle = sorted(
            (w for sid, w in self._workers.items()
             if sid != incoming and w.running and not w.busy),
            key=lambda w: w.last_used,
        )
        while self.running_count() >= config.MAX_RUNNING:
            if not idle:
                raise RuntimeError(
                    f"all {config.MAX_RUNNING} running MCP servers are busy — "
                    "wait for one to finish, or raise CHAT_MAX_RUNNING"
                )
            await idle.pop(0).stop()

    async def reap_idle(self, timeout: float) -> list[str]:
        """Stop workers nobody has used for `timeout` seconds.

        Left alone, a server started to answer "what tools do you have?" holds
        its child process for the life of the app.
        """
        stopped = []
        for sid, worker in list(self._workers.items()):
            if worker.running and not worker.busy and worker.idle_for > timeout:
                await worker.stop()
                stopped.append(sid)
        return stopped

    async def tools_of(self, sid: str, refresh: bool = False) -> list[ToolRef]:
        worker = await self.start(sid)
        if refresh:
            await worker.refresh_tools()
        spec = self.spec(sid)
        allow, deny = set(spec.policy.tool_allow), set(spec.policy.tool_deny)
        out = []
        for tool in worker.tools:
            if deny and tool.name in deny:
                continue
            if allow and tool.name not in allow:
                continue
            out.append(
                ToolRef(
                    qualified=qualify(sid, tool.name),
                    server=sid,
                    tool=tool.name,
                    description=tool.description or "",
                    schema=schema_of(tool),
                    annotations=getattr(tool, "annotations", None),
                )
            )
        return out

    async def active_tools(self) -> tuple[list[ToolRef], dict[str, ToolRef], list[dict]]:
        """Tools from every enabled server, plus whatever failed to start.

        A server that will not start yields a note rather than aborting the
        turn — one broken entry in a catalogue of a dozen should not stop the
        conversation.
        """
        refs: list[ToolRef] = []
        index: dict[str, ToolRef] = {}
        problems: list[dict] = []

        for spec in self.specs():
            if not spec.enabled:
                continue
            try:
                found = await self.tools_of(spec.id)
            except Exception as err:
                problems.append({"server": spec.id, "error": str(err)})
                continue
            for ref in found:
                if ref.qualified in index:
                    # Only possible after truncation; disambiguate rather than drop.
                    suffix = 2
                    while f"{ref.qualified}_{suffix}" in index:
                        suffix += 1
                    ref.qualified = f"{ref.qualified}_{suffix}"
                index[ref.qualified] = ref
                refs.append(ref)

        return refs, index, problems

    async def call(self, ref: ToolRef, arguments: dict):
        worker = await self.start(ref.server)
        return await worker.call(ref.tool, arguments, timeout=self.spec(ref.server).policy.call_timeout)

    # -- reporting -----------------------------------------------------------

    def status(self) -> list[dict]:
        """Everything the browser is allowed to know. No secret values."""
        out = []
        for spec in self.specs():
            worker = self._workers.get(spec.id)
            payload = spec.to_dict()
            payload["secrets"] = self.env.report(spec.secret_refs())
            payload["state"] = (
                worker.status()
                if worker
                else {"running": False, "error": None, "tools": 0, "calls": 0,
                      "failures": 0, "uptime": None, "instructions": "", "server_name": ""}
            )
            payload["category_label"] = catalog.CATEGORY_LABELS.get(spec.category, spec.category)
            out.append(payload)
        return out

    async def shutdown(self) -> None:
        await asyncio.gather(
            *(w.stop() for w in self._workers.values()), return_exceptions=True
        )
        self._workers.clear()
