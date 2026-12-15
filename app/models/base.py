"""What a model adapter has to provide, and the shapes both sides agree on.

`servers/sql-report-mcp/clients/report_agent.py` has an adapter pair with
`begin(system, user)` — it starts a conversation from one user message and keeps
the history only in the provider's own format. That is enough for a one-shot
CLI run and not enough here: a chat has many turns, the history has to survive a
restart, and switching model mid-conversation has to keep what was said.

So the transcript is provider-neutral and lives outside the adapter. `load()`
rebuilds the provider's native array from it, which is what makes swapping
Gemini for Claude between turns work at all.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, ClassVar, Protocol

SYSTEM = """You are a capable assistant with access to tools from MCP servers the
user has connected. The tools are named `server__tool` — the part before the
double underscore says which server it came from.

How to work:

- Reach for a tool when it can answer better than you can. Say what you are
  about to do only when it is not obvious from the request.
- Read what a tool gives back before acting on it. If a tool reports an error,
  read the message and adjust rather than repeating the same call.
- Never invent a value you have not seen. If a tool can tell you the real
  column names, table names or file names, ask it first.
- When a tool writes a file, tell the user its name.
- Answer in the language the user wrote in.

Diagrams: write them as a ```mermaid fenced code block in your reply. The chat
draws them for the user as they arrive. Do not call a rendering tool to show a
diagram — that produces an image file nobody asked for and takes seconds longer.
Only reach for one if the user asks for a diagram as a *file* they can download.

Finish by answering the question. A list of tool calls is not an answer.
"""


@dataclass(slots=True)
class ToolCall:
    id: str
    name: str  # the namespaced name, e.g. mermaid__render_chart
    arguments: dict


@dataclass(slots=True)
class ToolResult:
    call_id: str
    name: str
    text: str
    is_error: bool = False
    images: list[dict] = field(default_factory=list)


@dataclass(slots=True)
class Reply:
    text: str = ""
    calls: list[ToolCall] = field(default_factory=list)
    finish_reason: str = ""
    usage: dict | None = None


@dataclass(slots=True)
class ToolSpec:
    """A tool as the model is told about it."""

    name: str
    description: str
    schema: dict


# A turn is a plain dict so it can be written to JSON and read back:
#   {"role": "user",      "text": ...}
#   {"role": "assistant", "text": ..., "calls": [ToolCall-shaped dicts]}
#   {"role": "tool",      "results": [ToolResult-shaped dicts]}
Turn = dict


class Adapter(Protocol):
    provider: ClassVar[str]
    model: str

    def configure(self, tools: list[ToolSpec], system: str) -> None: ...

    def load(self, transcript: list[Turn]) -> None: ...

    async def step(self, on_text: Callable[[str], Awaitable[None]] | None = None) -> Reply: ...

    def record(self, results: list[ToolResult]) -> None: ...


def simplify(schema: Any) -> Any:
    """Flatten `anyOf: [X, null]` into plain X.

    Lifted from report_agent.py:99-123. Pydantic renders an optional argument as
    a union with null; Gemini copes, smaller models emit the union back as a
    literal. The argument stays optional either way — it is absent from
    `required` — so dropping the null branch loses nothing.
    """
    if isinstance(schema, list):
        return [simplify(item) for item in schema]
    if not isinstance(schema, dict):
        return schema

    variants = schema.get("anyOf") or schema.get("oneOf")
    if variants:
        concrete = [v for v in variants if isinstance(v, dict) and v.get("type") != "null"]
        if len(concrete) == 1:
            merged = {**concrete[0]}
            for key in ("title", "description", "default"):
                if key in schema and key not in merged:
                    merged[key] = schema[key]
            return simplify(merged)

    return {key: simplify(value) for key, value in schema.items()}


def deref(schema: Any, root: Any = None, depth: int = 0) -> Any:
    """Inline `$ref`/`$defs` so a schema stands on its own.

    Gemini takes `$defs`/`$ref` as-is through `parameters_json_schema`. Whether
    Anthropic's tool schemas do over Vertex is not something this repo has
    established, so this is the contingency: if a tool call 400s on a schema
    shape, run it through here first.
    """
    if root is None:
        root = schema
    if depth > 12:
        return {"type": "object"}

    if isinstance(schema, list):
        return [deref(item, root, depth + 1) for item in schema]
    if not isinstance(schema, dict):
        return schema

    if "$ref" in schema and isinstance(schema["$ref"], str):
        pointer = schema["$ref"]
        if pointer.startswith("#/"):
            target: Any = root
            for part in pointer[2:].split("/"):
                if isinstance(target, dict) and part in target:
                    target = target[part]
                else:
                    return {"type": "object"}
            merged = {k: v for k, v in schema.items() if k != "$ref"}
            return {**deref(target, root, depth + 1), **merged}

    return {k: deref(v, root, depth + 1) for k, v in schema.items() if k != "$defs"}
