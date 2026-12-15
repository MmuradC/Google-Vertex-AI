"""What an MCP server registration looks like, and what it is allowed to be.

The validation here is the whole of "add your own MCP server" being safe. A spec
arrives as JSON from a browser form; without a command allow-list it is a text
box that runs arbitrary programs, and without a URL policy it is a text box that
makes this process fetch arbitrary internal addresses.
"""

from __future__ import annotations

import dataclasses
import pathlib
import re
import shutil
from dataclasses import dataclass, field
from typing import Any, Literal

import config
from env import looks_like_literal_secret

ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,23}$")

CATEGORIES = (
    "database", "filesystem", "cloud", "github", "fetch",
    "fileformat", "diagram", "utility", "custom",
)

# Programs a stdio spec may launch. Anything else is a 400. `docker` is here
# because several published servers ship only as an image; it is the widest
# entry in the list and the one to remove first if that matters to you.
COMMANDS = {"npx", "uvx", "uv", "node", "python3", "docker"}

TRANSPORTS = ("stdio", "http", "sse")
CONFIRM_MODES = ("never", "destructive", "always")

LOOPBACK = re.compile(r"^http://(127\.0\.0\.1|localhost)(:\d+)?(/|$)")


class SpecError(ValueError):
    """A registration that will not be accepted."""


@dataclass
class Transport:
    kind: Literal["stdio", "http", "sse"] = "stdio"
    # stdio
    command: str = ""
    args: list[str] = field(default_factory=list)
    cwd: str | None = None
    env: dict[str, str] = field(default_factory=dict)
    # http / sse
    url: str = ""
    headers: dict[str, str] = field(default_factory=dict)
    auth: Literal["none", "google-adc", "bearer"] = "none"
    bearer: str = ""
    timeout: float = 30.0
    sse_read_timeout: float = 300.0
    terminate_on_close: bool = True


@dataclass
class Policy:
    confirm: Literal["never", "destructive", "always"] = "destructive"
    tool_allow: list[str] = field(default_factory=list)
    tool_deny: list[str] = field(default_factory=list)
    call_timeout: float = config.TOOL_TIMEOUT
    max_result_chars: int = config.MAX_TOOL_CHARS


@dataclass
class ServerSpec:
    id: str
    label: str = ""
    category: str = "custom"
    description: str = ""
    enabled: bool = False
    autostart: bool = False
    source: Literal["builtin", "user"] = "user"
    notes: str = ""
    transport: Transport = field(default_factory=Transport)
    policy: Policy = field(default_factory=Policy)

    def to_dict(self) -> dict:
        return dataclasses.asdict(self)

    def secret_refs(self):
        """Every ${VAR} this spec depends on.

        `args` is in here because some servers take their credential as a
        command-line argument rather than an environment variable — the
        PostgreSQL server takes a whole connection URL that way.
        """
        return [
            self.transport.env,
            self.transport.headers,
            self.transport.bearer,
            self.transport.args,
            self.transport.url,
        ]


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------


def _str_map(raw: Any, where: str) -> dict[str, str]:
    if raw in (None, ""):
        return {}
    if not isinstance(raw, dict):
        raise SpecError(f"{where} must be an object of name/value pairs")
    out = {}
    for key, value in raw.items():
        if not isinstance(key, str) or not key:
            raise SpecError(f"{where} has an empty name")
        if not isinstance(value, (str, int, float)):
            raise SpecError(f"{where}.{key} must be a string")
        out[key] = str(value)
    return out


def from_dict(raw: dict, *, source: str = "user") -> ServerSpec:
    if not isinstance(raw, dict):
        raise SpecError("a server spec must be an object")

    sid = str(raw.get("id", "")).strip()
    if not ID.match(sid):
        raise SpecError(
            "id must be 1-24 characters of lowercase letters, digits, - or _, "
            "starting with a letter or digit"
        )

    category = str(raw.get("category", "custom")).strip() or "custom"
    if category not in CATEGORIES:
        raise SpecError(f"category must be one of {', '.join(CATEGORIES)}")

    raw_transport = raw.get("transport")
    if raw_transport is None:
        raw_transport = {}
    if not isinstance(raw_transport, dict):
        raise SpecError("transport must be an object")
    kind = str(raw_transport.get("kind", "stdio")).strip()
    if kind not in TRANSPORTS:
        raise SpecError(f"transport.kind must be one of {', '.join(TRANSPORTS)}")

    raw_args = raw_transport.get("args") or []
    if not isinstance(raw_args, list):
        raise SpecError("transport.args must be a list")
    args = []
    for item in raw_args:
        if not isinstance(item, (str, int, float)):
            raise SpecError("transport.args entries must be strings")
        args.append(str(item))

    try:
        timeout = float(raw_transport.get("timeout", 30.0))
        sse_read_timeout = float(raw_transport.get("sse_read_timeout", 300.0))
    except (TypeError, ValueError) as error:
        raise SpecError("transport timeouts must be numbers") from error
    if timeout <= 0 or sse_read_timeout <= 0:
        raise SpecError("transport timeouts must be positive")

    transport = Transport(
        kind=kind,
        command=str(raw_transport.get("command", "") or ""),
        args=args,
        cwd=(str(raw_transport["cwd"]) if raw_transport.get("cwd") else None),
        env=_str_map(raw_transport.get("env"), "transport.env"),
        url=str(raw_transport.get("url", "") or ""),
        headers=_str_map(raw_transport.get("headers"), "transport.headers"),
        auth=str(raw_transport.get("auth", "none") or "none"),
        bearer=str(raw_transport.get("bearer", "") or ""),
        timeout=timeout,
        sse_read_timeout=sse_read_timeout,
        terminate_on_close=bool(raw_transport.get("terminate_on_close", True)),
    )
    if transport.auth not in ("none", "google-adc", "bearer"):
        raise SpecError("transport.auth must be none, google-adc or bearer")

    raw_policy = raw.get("policy")
    if raw_policy is None:
        raw_policy = {}
    if not isinstance(raw_policy, dict):
        raise SpecError("policy must be an object")
    confirm = str(raw_policy.get("confirm", "destructive"))
    if confirm not in CONFIRM_MODES:
        raise SpecError(f"policy.confirm must be one of {', '.join(CONFIRM_MODES)}")
    raw_allow = raw_policy.get("tool_allow") or []
    raw_deny = raw_policy.get("tool_deny") or []
    if not isinstance(raw_allow, list) or not isinstance(raw_deny, list):
        raise SpecError("policy.tool_allow and policy.tool_deny must be lists")
    try:
        call_timeout = float(raw_policy.get("call_timeout", config.TOOL_TIMEOUT))
        max_result_chars = int(
            raw_policy.get("max_result_chars", config.MAX_TOOL_CHARS)
        )
    except (TypeError, ValueError) as error:
        raise SpecError("policy limits must be numeric") from error
    if call_timeout <= 0 or max_result_chars <= 0:
        raise SpecError("policy.call_timeout and policy.max_result_chars must be positive")
    policy = Policy(
        confirm=confirm,
        tool_allow=[str(t) for t in raw_allow],
        tool_deny=[str(t) for t in raw_deny],
        call_timeout=call_timeout,
        max_result_chars=max_result_chars,
    )

    spec = ServerSpec(
        id=sid,
        label=str(raw.get("label") or sid),
        category=category,
        description=str(raw.get("description") or ""),
        enabled=bool(raw.get("enabled", False)),
        autostart=bool(raw.get("autostart", False)),
        source="builtin" if source == "builtin" else "user",
        notes=str(raw.get("notes") or ""),
        transport=transport,
        policy=policy,
    )
    return spec


def merge(base: ServerSpec, patch: dict) -> ServerSpec:
    """Apply a partial update, keeping anything the patch does not mention."""
    merged = base.to_dict()
    for key, value in patch.items():
        if key in ("transport", "policy") and isinstance(value, dict):
            merged[key] = {**merged[key], **value}
        elif key in merged and key not in ("id", "source"):
            merged[key] = value
    return from_dict(merged, source=base.source)


# ---------------------------------------------------------------------------
# Validation — the part that keeps a text box from being a shell
# ---------------------------------------------------------------------------


def validate(spec: ServerSpec, *, trusted: bool = False) -> None:
    """Raise SpecError unless this spec is safe to launch.

    `trusted` is for the built-in catalog, whose commands are absolute paths
    inside this repo and whose workspace arguments are set by us.
    """
    transport = spec.transport

    for where, mapping in (("env", transport.env), ("headers", transport.headers)):
        for key, value in mapping.items():
            if looks_like_literal_secret(key, value):
                raise SpecError(
                    f"transport.{where}.{key} looks like a secret typed in directly. "
                    f"Put the value in .env and reference it here as ${{NAME}}."
                )
    if transport.bearer and looks_like_literal_secret("token", transport.bearer):
        raise SpecError(
            "transport.bearer must be a ${NAME} reference to a value in .env, "
            "not the token itself."
        )

    if transport.kind == "stdio":
        _validate_stdio(spec, trusted=trusted)
    else:
        _validate_remote(spec)


def _validate_stdio(spec: ServerSpec, *, trusted: bool) -> None:
    command = spec.transport.command.strip()
    if not command:
        raise SpecError("a stdio server needs a command")

    if "/" in command:
        path = pathlib.Path(command)
        if not path.is_absolute():
            raise SpecError("a command with a path must be absolute")
        if not trusted and not path.is_relative_to(config.ROOT):
            raise SpecError(
                f"an absolute command must live inside {config.ROOT}. "
                f"Otherwise use one of: {', '.join(sorted(COMMANDS))}"
            )
        if not path.exists():
            raise SpecError(f"{path} does not exist")
    elif command not in COMMANDS:
        raise SpecError(
            f"{command!r} is not an allowed command. Use one of "
            f"{', '.join(sorted(COMMANDS))}, or an absolute path inside {config.ROOT}."
        )
    elif shutil.which(command) is None:
        raise SpecError(f"{command} is not installed or not on PATH")

    if spec.transport.cwd:
        cwd = pathlib.Path(spec.transport.cwd).expanduser().resolve()
        if not cwd.is_dir():
            raise SpecError(f"cwd {cwd} is not a directory")
        if not trusted and not (
            cwd.is_relative_to(config.ROOT) or cwd.is_relative_to(config.WORKSPACE)
        ):
            raise SpecError("cwd must be inside this repo or the workspace")

    if not trusted:
        _validate_paths(spec)


PRIVATE_NAMES = (".env", ".venv", ".git", ".ssh", "id_rsa", ".aws", ".config")


def _validate_paths(spec: ServerSpec) -> None:
    """Constrain path-shaped arguments, distinguishing programs from roots.

    Two different things arrive as argv. A *file* is the server being launched
    — `node /repo/servers/mermaid-mcp/src/index.js` — and pointing at one inside
    this repo is exactly what "add your own MCP server" means. A *directory* is
    a root being handed to a filesystem, git or sqlite server, and that is the
    one that has to stay in the workspace: rooting a filesystem server at the
    repo would hand it `.env`.

    So files may live in the repo or the workspace; directories must be in the
    workspace; and nothing may name a private path on the way there.
    """
    for argument in spec.transport.args:
        if not argument.startswith(("/", "~", "./", "../")):
            continue
        try:
            resolved = pathlib.Path(argument).expanduser().resolve()
        except OSError as err:
            raise SpecError(f"cannot resolve path argument {argument!r}: {err}") from err

        if any(part in PRIVATE_NAMES for part in resolved.parts):
            raise SpecError(f"path argument {argument!r} points at something private")

        in_workspace = resolved.is_relative_to(config.WORKSPACE)
        in_repo = resolved.is_relative_to(config.ROOT)

        if resolved.is_dir() and not in_workspace:
            raise SpecError(
                f"a directory argument must be inside the workspace "
                f"({config.WORKSPACE}); {argument!r} is not. A server given a "
                "directory can read everything under it."
            )
        if not resolved.is_dir() and not (in_workspace or in_repo):
            raise SpecError(
                f"a file argument must be inside this repo or the workspace; "
                f"{argument!r} resolves to {resolved}"
            )
        if not resolved.exists():
            raise SpecError(f"path argument {argument!r} does not exist")


def _validate_remote(spec: ServerSpec) -> None:
    url = spec.transport.url.strip()
    if not url:
        raise SpecError(f"a {spec.transport.kind} server needs a url")
    if not (url.startswith("https://") or LOOPBACK.match(url)):
        raise SpecError(
            "url must be https://, or http:// on 127.0.0.1 or localhost. "
            "Plain http to another host would send whatever this server holds "
            "over the network in the clear."
        )
    if spec.transport.auth == "bearer" and not spec.transport.bearer:
        raise SpecError("auth is bearer but no bearer reference was given")
