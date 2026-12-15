#!/usr/bin/env python3
"""Drive the sql-report MCP server with a model of your choosing.

    .venv/bin/python clients/report_agent.py "son 30 günde bölge bazında gecikme raporu"
    .venv/bin/python clients/report_agent.py --backend local "..."

Two backends, one tool loop. The MCP plumbing, the pipeline prompt and the loop
are identical either way — only "hand the model some tools and read back what it
wants to call" differs, so that is the only thing behind the interface:

    vertex  Gemini on Vertex AI, through the Gen AI SDK
    local   anything serving an OpenAI-compatible /v1/chat/completions:
            llama.cpp's llama-server, LM Studio, Ollama, vLLM

The point of running both is that the pipeline's value shows up as the gap
between them. A strong model mostly gets there without the scaffolding; a small
local one needs `inspect_tables` to know that `release_cause` never says
'SUCCESS', and needs `cleaning_plan` to know the latency column has a tail.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import pathlib
import sys
import time
from contextlib import AsyncExitStack

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

HERE = pathlib.Path(__file__).resolve().parent
SERVER = HERE.parent / "src" / "index.py"

MAX_TURNS = int(os.environ.get("REPORT_AGENT_MAX_TURNS", "24"))

# Tool results go back into the model's context every turn. Gemini can take the
# lot; a local model on a 16k window cannot, and the first thing to overflow is
# inspect_tables on a 30-column table.
MAX_TOOL_CHARS = int(os.environ.get("REPORT_AGENT_MAX_TOOL_CHARS", "8000"))

SYSTEM = """You are a data analyst. You answer requests for reports by querying
BigQuery through the tools you have been given, and you finish by writing an
Excel workbook.

Work through the tools in this order, one call at a time:

  1. start_report      with the user's request, exactly as they wrote it
  2. inspect_tables    on the tables start_report suggested
  3. profile_columns   on the table holding the measures you plan to report
  4. cleaning_plan     on that same table
  5. run_report_query  with the SELECT you write yourself
  6. export_excel      with the handle run_report_query gave you

Rules:

- Never filter on a value you have not seen in inspect_tables output. If you
  guess, the query returns nothing and an empty report is indistinguishable
  from a real one.
- Aggregate in SQL. Do not select raw rows and summarise them yourself.
- Qualify every table as `project.dataset.table` in backticks.
- Decide which cleaning_plan rules this report should take, apply them in the
  SQL, and pass the ones you took to export_excel as `notes`.
- When export_excel returns a path, you are done. Reply with the path, the row
  count, and the cleaning decisions you made. Do not call more tools.
"""


# ---------------------------------------------------------------------------
# Shared plumbing
# ---------------------------------------------------------------------------


class ToolCall:
    __slots__ = ("id", "name", "arguments")

    def __init__(self, name: str, arguments: dict, call_id: str = ""):
        self.id = call_id
        self.name = name
        self.arguments = arguments


class Reply:
    __slots__ = ("text", "calls")

    def __init__(self, text: str = "", calls: list[ToolCall] | None = None):
        self.text = text
        self.calls = calls or []


def schema_of(tool) -> dict:
    """mcp renamed this field between 1.x and 2.x; accept either."""
    return getattr(tool, "input_schema", None) or getattr(tool, "inputSchema", {}) or {}


def simplify(schema):
    """Flatten `anyOf: [X, null]` into plain X.

    Pydantic renders an optional argument as a union with null. Gemini copes;
    smaller local models routinely emit `"notes": {"anyOf": ...}` back as a
    literal, or refuse the call outright. The argument stays optional either
    way — it is absent from `required` — so dropping the null branch loses
    nothing and removes a shape these models handle badly.
    """
    if isinstance(schema, list):
        return [simplify(item) for item in schema]
    if not isinstance(schema, dict):
        return schema

    variants = schema.get("anyOf") or schema.get("oneOf")
    if variants:
        concrete = [v for v in variants if v.get("type") != "null"]
        if len(concrete) == 1:
            merged = {**concrete[0]}
            for key in ("title", "description", "default"):
                if key in schema and key not in merged:
                    merged[key] = schema[key]
            return simplify(merged)

    return {key: simplify(value) for key, value in schema.items()}


def result_text(result) -> str:
    """Flatten an MCP tool result to the text the model reads back."""
    blocks = [b.text for b in getattr(result, "content", []) if getattr(b, "text", None)]
    body = "\n".join(blocks)
    failed = getattr(result, "is_error", None) or getattr(result, "isError", False)
    if failed:
        return f"ERROR: {body}"
    if len(body) > MAX_TOOL_CHARS:
        return (
            body[:MAX_TOOL_CHARS]
            + f"\n... [{len(body) - MAX_TOOL_CHARS:,} more characters truncated; "
            "narrow the arguments if you need the rest]"
        )
    return body


# ---------------------------------------------------------------------------
# Backends
# ---------------------------------------------------------------------------


class VertexBackend:
    """Gemini on Vertex AI.

    The SDK can take an MCP `ClientSession` in `config.tools` directly, but that
    path deep-copies the config and a live session holds asyncio objects that
    cannot be pickled — the same failure ../../examples/migration-assistant hit. So the tool
    loop stays explicit and the SDK's own is turned off.
    """

    label = "vertex"

    def __init__(self, model: str, tools: list, project: str, location: str):
        from google import genai
        from google.genai import types

        self.types = types
        self.model = model
        self.client = genai.Client(vertexai=True, project=project, location=location)
        self.config = types.GenerateContentConfig(
            tools=[
                types.Tool(
                    function_declarations=[
                        types.FunctionDeclaration(
                            name=t.name,
                            description=(t.description or "")[:1024],
                            # Raw JSON Schema: the OpenAPI-subset `parameters`
                            # field rejects shapes the MCP SDK emits.
                            parameters_json_schema=simplify(schema_of(t)),
                        )
                        for t in tools
                    ]
                )
            ],
            temperature=0,
            max_output_tokens=8192,
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
        )
        self.contents: list = []

    def begin(self, system: str, user: str) -> None:
        self.config.system_instruction = system
        self.contents = [
            self.types.Content(role="user", parts=[self.types.Part(text=user)])
        ]

    async def step(self) -> Reply:
        response = await self.client.aio.models.generate_content(
            model=self.model, contents=self.contents, config=self.config
        )
        candidate = response.candidates[0]
        self.contents.append(candidate.content)

        calls = [
            ToolCall(part.function_call.name, dict(part.function_call.args or {}))
            for part in (candidate.content.parts or [])
            if part.function_call
        ]
        if calls:
            return Reply(calls=calls)

        reason = candidate.finish_reason
        if reason and reason.name != "STOP":
            print(f"      (finish_reason: {reason.name})", file=sys.stderr)
        return Reply(text=response.text or "")

    def record(self, results: list[tuple[ToolCall, str]]) -> None:
        self.contents.append(
            self.types.Content(
                role="user",
                parts=[
                    self.types.Part.from_function_response(
                        name=call.name, response={"result": body}
                    )
                    for call, body in results
                ],
            )
        )


class LocalBackend:
    """Any OpenAI-compatible /v1/chat/completions endpoint."""

    label = "local"

    def __init__(self, model: str, tools: list, base_url: str, api_key: str, ctx: int):
        import requests

        self.session = requests.Session()
        self.url = base_url.rstrip("/") + "/chat/completions"
        self.api_key = api_key
        self.model = model
        self.ctx = ctx
        self.tools = [
            {
                "type": "function",
                "function": {
                    "name": t.name,
                    "description": (t.description or "")[:1024],
                    "parameters": simplify(schema_of(t)),
                },
            }
            for t in tools
        ]
        self.messages: list[dict] = []

    def begin(self, system: str, user: str) -> None:
        self.messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]

    async def step(self) -> Reply:
        payload = {
            "model": self.model,
            "messages": self.messages,
            "tools": self.tools,
            "tool_choice": "auto",
            "temperature": 0,
            "max_tokens": 4096,
        }
        response = await asyncio.to_thread(
            self.session.post,
            self.url,
            json=payload,
            headers={"Authorization": f"Bearer {self.api_key}"},
            timeout=1800,
        )
        if response.status_code != 200:
            raise RuntimeError(f"HTTP {response.status_code}: {response.text[:800]}")

        body = response.json()
        used = (body.get("usage") or {}).get("prompt_tokens")
        if used and used > self.ctx * 0.85:
            # Say so before the server starts dropping the front of the
            # conversation, which it does silently — the run keeps going and
            # the model just stops remembering what inspect_tables told it.
            print(
                f"       ! context {used:,}/{self.ctx:,} tokens — lower "
                f"REPORT_AGENT_MAX_TOOL_CHARS or raise --ctx",
                file=sys.stderr,
            )

        message = body["choices"][0]["message"]
        self.messages.append(message)

        calls = []
        for raw in message.get("tool_calls") or []:
            function = raw["function"]
            arguments = function.get("arguments") or "{}"
            if isinstance(arguments, str):
                try:
                    arguments = json.loads(arguments)
                except json.JSONDecodeError:
                    # A malformed call is worth reporting to the model rather
                    # than crashing the run — it usually recovers on the retry.
                    arguments = {"__malformed__": arguments}
            calls.append(ToolCall(function["name"], arguments, raw.get("id", "")))

        if calls:
            return Reply(calls=calls)
        return Reply(text=message.get("content") or "")

    def record(self, results: list[tuple[ToolCall, str]]) -> None:
        for call, body in results:
            self.messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call.id,
                    "name": call.name,
                    "content": body,
                }
            )


# ---------------------------------------------------------------------------
# The loop
# ---------------------------------------------------------------------------


async def run_agent(backend, session: ClientSession, prompt: str) -> str:
    backend.begin(SYSTEM, prompt)
    started = time.monotonic()

    for turn in range(1, MAX_TURNS + 1):
        reply = await backend.step()

        if not reply.calls:
            print(f"\n  finished in {turn} turns, {time.monotonic() - started:.0f}s")
            return reply.text or "(the model returned no text)"

        results = []
        for call in reply.calls:
            preview = json.dumps(call.arguments, ensure_ascii=False)[:100]
            print(f"  [{turn:2}] {call.name}({preview}{'…' if len(preview) == 100 else ''})")

            if "__malformed__" in call.arguments:
                body = "ERROR: your tool call arguments were not valid JSON. Retry."
            else:
                try:
                    raw = await session.call_tool(
                        call.name, call.arguments, read_timeout_seconds=900
                    )
                    body = result_text(raw)
                except Exception as err:
                    # Surface tool failures to the model, not the user.
                    body = f"ERROR: {type(err).__name__}: {err}"

            first = body.split("\n", 1)[0][:150]
            print(f"       -> {first}{'…' if len(body) > len(first) else ''}")
            results.append((call, body))

        backend.record(results)

    return f"(stopped after {MAX_TURNS} turns without finishing)"


async def run(args) -> int:
    parameters = StdioServerParameters(
        command=sys.executable, args=[str(SERVER)], env={**os.environ}
    )

    async with AsyncExitStack() as stack:
        read, write = await stack.enter_async_context(stdio_client(parameters))
        session = await stack.enter_async_context(ClientSession(read, write))
        await session.initialize()
        tools = (await session.list_tools()).tools
        print(f"sql-report: {len(tools)} tools")

        if args.backend == "vertex":
            backend = VertexBackend(
                args.model or os.environ.get("VERTEX_MODEL", "gemini-2.5-flash"),
                tools,
                os.environ.get("GOOGLE_CLOUD_PROJECT", "").strip(),
                os.environ.get("GOOGLE_CLOUD_LOCATION", "us-central1"),
            )
        else:
            backend = LocalBackend(
                args.model or os.environ.get("LOCAL_MODEL", "local-model"),
                tools,
                args.base_url,
                os.environ.get("LOCAL_API_KEY", "no-key"),
                args.ctx,
            )

        print(f"backend: {backend.label} / {backend.model}")
        print(f'prompt:  "{args.prompt}"\n')

        answer = await run_agent(backend, session, args.prompt)

    out = HERE.parent / "reports" / f"answer-{backend.label}.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(f"# {args.prompt}\n\nbackend: {backend.label} / {backend.model}\n\n{answer}\n")
    print(f"\n{'-' * 70}\n{answer}\n{'-' * 70}\nsaved to {out}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Drive the sql-report MCP server with Vertex AI or a local model.",
    )
    parser.add_argument("prompt", help="The report request, in plain language.")
    parser.add_argument(
        "--backend", choices=["vertex", "local"], default="vertex",
        help="Which model drives the pipeline. Default: vertex.",
    )
    parser.add_argument(
        "--model",
        help="Model id. Default: gemini-2.5-flash (vertex) or $LOCAL_MODEL (local).",
    )
    parser.add_argument(
        "--base-url",
        default=os.environ.get("LOCAL_BASE_URL", "http://127.0.0.1:8080/v1"),
        help="OpenAI-compatible endpoint for --backend local.",
    )
    parser.add_argument(
        "--ctx", type=int, default=32768, help="Context window of the local model."
    )
    args = parser.parse_args()

    if not SERVER.exists():
        print(f"MCP server not found at {SERVER}", file=sys.stderr)
        return 1
    if args.backend == "vertex" and not os.environ.get("GOOGLE_CLOUD_PROJECT", "").strip():
        print("GOOGLE_CLOUD_PROJECT is required for --backend vertex.", file=sys.stderr)
        return 1
    return asyncio.run(run(args))


if __name__ == "__main__":
    raise SystemExit(main())
