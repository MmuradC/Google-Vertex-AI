#!/usr/bin/env python3
"""Vertex AI Gemini driving three MCP servers to migrate legacy SQL to BigQuery.

Two servers are Google-managed and remote (OAuth + IAM, nothing to host); the
third is the local Mermaid stdio server in ../../servers/mermaid-mcp. Gemini decides which
tools to call — this file wires up the connections and runs the tool loop.

The Gen AI SDK can accept an MCP `ClientSession` directly in `config.tools`, but
that path deep-copies the config (`config.model_copy(deep=True)`) and a live
session holds asyncio objects that cannot be pickled. So the loop here is
explicit: MCP tool schemas go out as function declarations, function calls come
back, and results are dispatched to whichever server owns the tool.
"""

import argparse
import asyncio
import json
import os
import pathlib
import sys
from contextlib import AsyncExitStack

import google.auth
from google import genai
from google.auth.transport.requests import Request
from google.genai import types
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
MERMAID_SERVER = ROOT / "servers" / "mermaid-mcp" / "src" / "index.js"

PROJECT = os.environ.get("GOOGLE_CLOUD_PROJECT", "").strip()
PROJECT_NUMBER = os.environ.get("GOOGLE_CLOUD_PROJECT_NUMBER", "").strip()
LOCATION = os.environ.get("GOOGLE_CLOUD_LOCATION", "us-central1")
MODEL = os.environ.get("VERTEX_MODEL", "gemini-2.5-flash")

MANAGED_SERVERS = {
    "migration": "https://bigquerymigration.googleapis.com/mcp",
    "datatransfer": "https://bigquerydatatransfer.googleapis.com/mcp",
}

MAX_TURNS = 20

PROMPT = """You are helping migrate a data warehouse from {dialect} to BigQuery.

Google Cloud project number: {project_number}
Translation location: us

Do all of the following, using your tools:

1. Translate the SQL below with the BigQuery Migration tools. Source dialect is
   `{dialect}`, target dialect is `BigQuery` — both are required arguments.
   Translation is asynchronous: translate_query returns a translation ID with
   state RUNNING, so poll get_translation with that ID until the state is
   SUCCEEDED, then read `translatedQuery`. RelationNotFound entries in
   translationLogs are expected here (no source metadata file was supplied) and
   do not mean the translation failed.
2. Explain what changed and why. Compare the input and the translated output
   yourself and cover every {dialect}-specific construct the translation
   rewrote, added or dropped — including quiet ones like added CAST/ROUND
   wrappers or string-comparison changes. Do not work from a fixed list.
3. Draw the resulting data flow as a Mermaid diagram and render it to a PNG:
   source tables on the left, transformation steps in the middle, the final
   report on the right.

Finish every tool call first — in particular the diagram must already be
rendered — and only then write your final message. It must contain all three of
these, in this order:
  - the full translated GoogleSQL in a ```sql code block
  - one bullet per construct from step 2, written as
    `- OLD` -> `NEW` — why. Do not use a markdown table.
  - the full path to the rendered PNG

{dialect} SQL:
```sql
{sql}
```
"""


def google_auth_headers(project: str) -> dict[str, str]:
    """Bearer token from Application Default Credentials, as the managed servers expect."""
    credentials, _ = google.auth.default(
        scopes=["https://www.googleapis.com/auth/cloud-platform"]
    )
    credentials.refresh(Request())
    return {
        "Authorization": f"Bearer {credentials.token}",
        "x-goog-user-project": project,
    }


async def open_managed_server(stack: AsyncExitStack, url: str, headers) -> ClientSession:
    """Connect to a Google-managed MCP server over streamable HTTP."""
    # In mcp 2.x auth headers ride on the httpx client, not the transport call.
    http_client = await stack.enter_async_context(create_mcp_http_client(headers=headers))
    read, write = await stack.enter_async_context(
        streamable_http_client(url, http_client=http_client)
    )
    session = await stack.enter_async_context(ClientSession(read, write))
    await session.initialize()
    return session


async def open_mermaid_server(stack: AsyncExitStack) -> ClientSession:
    """Start the local Mermaid MCP server over stdio."""
    params = StdioServerParameters(
        command="node",
        args=[str(MERMAID_SERVER)],
        env={
            **os.environ,
            # Gemini takes tool results as text, so an inline PNG would be dead
            # weight — the server returns the saved path only.
            "MERMAID_MAX_INLINE_BYTES": "0",
            "MERMAID_CHARTS_DIR": str(HERE / "charts"),
        },
    )
    read, write = await stack.enter_async_context(stdio_client(params))
    session = await stack.enter_async_context(ClientSession(read, write))
    await session.initialize()
    return session


async def collect_tools(
    sessions: dict[str, ClientSession],
) -> tuple[list[types.FunctionDeclaration], dict[str, ClientSession]]:
    """Turn every server's MCP tools into Gemini function declarations."""
    declarations: list[types.FunctionDeclaration] = []
    owner: dict[str, ClientSession] = {}

    for label, session in sessions.items():
        for tool in (await session.list_tools()).tools:
            if tool.name in owner:
                raise RuntimeError(f"two servers both expose a tool named {tool.name}")
            owner[tool.name] = session
            declarations.append(
                types.FunctionDeclaration(
                    name=tool.name,
                    description=(tool.description or "")[:1024],
                    # Raw JSON Schema, so $defs/$ref in the managed servers'
                    # schemas survive as-is.
                    parameters_json_schema=schema_of(tool),
                )
            )
        print(f"  {label}: {len(declarations)} tools registered so far")

    return declarations, owner


# mcp renamed these fields between 1.x and 2.x; accept either.
def schema_of(tool) -> dict:
    return getattr(tool, "input_schema", None) or getattr(tool, "inputSchema", {})


def result_to_response(result) -> dict:
    """Flatten an MCP tool result into something Gemini can read back."""
    structured = getattr(result, "structured_content", None) or getattr(
        result, "structuredContent", None
    )
    payload = structured or "\n".join(
        block.text for block in result.content if getattr(block, "text", None)
    )
    failed = getattr(result, "is_error", None) or getattr(result, "isError", False)
    return {"error": payload} if failed else {"result": payload}


async def run_agent(client, declarations, owner, prompt: str) -> str:
    tools = [types.Tool(function_declarations=declarations)]
    config = types.GenerateContentConfig(
        tools=tools,
        temperature=0,
        max_output_tokens=8192,
        # The loop below is the tool loop; the SDK must not run its own.
        automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
    )
    contents: list[types.Content] = [
        types.Content(role="user", parts=[types.Part(text=prompt)])
    ]
    previous_call: str | None = None
    repeats = 0

    for turn in range(MAX_TURNS):
        response = await client.aio.models.generate_content(
            model=MODEL, contents=contents, config=config
        )
        candidate = response.candidates[0]
        contents.append(candidate.content)

        calls = [p.function_call for p in (candidate.content.parts or []) if p.function_call]
        if not calls:
            if candidate.finish_reason and candidate.finish_reason.name != "STOP":
                print(f"  (finish_reason: {candidate.finish_reason.name})")
            return response.text or "(no text returned)"

        replies = []
        for call in calls:
            args = dict(call.args or {})
            preview = json.dumps(args)[:110]
            print(f"  [{turn + 1}] {call.name}({preview}{'…' if len(preview) == 110 else ''})")

            # Async tools (translation, batch workflows) return RUNNING until
            # they finish. The model re-polls immediately, so back off on its
            # behalf rather than burning every turn on the same question.
            signature = f"{call.name}:{json.dumps(args, sort_keys=True, default=str)}"
            if signature == previous_call:
                delay = min(2**repeats, 15)
                print(f"      (same call again — waiting {delay}s)")
                await asyncio.sleep(delay)
                repeats += 1
            else:
                previous_call, repeats = signature, 0

            try:
                result = await owner[call.name].call_tool(call.name, args)
                payload = result_to_response(result)
            except Exception as err:  # surface tool failures to the model, not the user
                payload = {"error": f"{type(err).__name__}: {err}"}
            print(f"      -> {json.dumps(payload, default=str)[:200]}")
            replies.append(
                types.Part.from_function_response(name=call.name, response=payload)
            )
        contents.append(types.Content(role="user", parts=replies))

    return f"(stopped after {MAX_TURNS} turns without a final answer)"


async def run(sql_path: pathlib.Path, dialect: str) -> int:
    sql = sql_path.read_text()
    client = genai.Client(vertexai=True, project=PROJECT, location=LOCATION)
    headers = google_auth_headers(PROJECT)

    async with AsyncExitStack() as stack:
        print("connecting to MCP servers")
        sessions = {
            "migration": await open_managed_server(
                stack, MANAGED_SERVERS["migration"], headers
            ),
            "datatransfer": await open_managed_server(
                stack, MANAGED_SERVERS["datatransfer"], headers
            ),
            "mermaid": await open_mermaid_server(stack),
        }
        declarations, owner = await collect_tools(sessions)

        print(f"\nasking {MODEL} to migrate {sql_path.name}")
        answer = await run_agent(
            client,
            declarations,
            owner,
            PROMPT.format(
                project_number=PROJECT_NUMBER, sql=sql, dialect=dialect
            ),
        )
        # Written first: a long answer can fail to print when stdout is a pipe.
        out = HERE / "answer.md"
        out.write_text(answer)
        print(f"\n{'-' * 70}\nanswer saved to {out}\n")
        try:
            print(answer)
        except BlockingIOError:
            print("(answer too large for this terminal — read the file above)")

    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Migrate legacy SQL with Vertex AI + MCP.")
    parser.add_argument(
        "sql",
        nargs="?",
        default=str(HERE / "sql" / "legacy_report.sql"),
        help="Legacy SQL file to migrate.",
    )
    parser.add_argument(
        "--dialect",
        default="Teradata",
        help="Source dialect: Teradata, Redshift, Snowflake, Oracle, HiveQL, "
        "Netezza, SQLServer, Postgresql, MySQL, Presto, Vertica, Db2 and more.",
    )
    args = parser.parse_args()

    if not PROJECT:
        print("GOOGLE_CLOUD_PROJECT is not set.", file=sys.stderr)
        return 1
    if not PROJECT_NUMBER:
        print("GOOGLE_CLOUD_PROJECT_NUMBER is not set.", file=sys.stderr)
        return 1
    if not MERMAID_SERVER.exists():
        print(f"Mermaid server not found at {MERMAID_SERVER}", file=sys.stderr)
        return 1

    return asyncio.run(run(pathlib.Path(args.sql), args.dialect))


if __name__ == "__main__":
    raise SystemExit(main())
