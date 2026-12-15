"""Gemini on Vertex AI.

Two details from `servers/sql-report-mcp/clients/report_agent.py:147-224` are
load-bearing and must not be "cleaned up":

- `parameters_json_schema=`, not `parameters=`. The OpenAPI-subset `parameters`
  field rejects the `$defs`/`$ref` shapes MCP servers emit.
- `automatic_function_calling(disable=True)`. The SDK will accept a live MCP
  `ClientSession` in `config.tools`, but that path runs
  `config.model_copy(deep=True)` over asyncio objects that cannot be pickled.
  The tool loop stays ours.
"""

from __future__ import annotations

import time
import uuid
from typing import Awaitable, Callable

from google import genai
from google.genai import types

import config
import gcloud
from models.base import Reply, ToolCall, ToolResult, ToolSpec, Turn, simplify

_cache: tuple[float, list[dict]] | None = None
CACHE_SECONDS = 600

# Vertex's Model Garden listing returns bare names — `supported_actions` and the
# token limits all come back empty — so chat models have to be told apart from
# the rest of the garden by name. Everything below is in the list and cannot
# hold a conversation: embeddings, speech, image and video generation, the Live
# API's audio models, and the description-only `-info` entries.
NOT_CHAT = (
    "embedding", "-tts", "image", "live-", "native-audio",
    "robotics", "-info", "computer-use",
)


def _is_chat_model(name: str) -> bool:
    return name.startswith("gemini") and not any(part in name for part in NOT_CHAT)


def _version_key(name: str) -> tuple:
    """Sort newest first: 3.6 above 3.5 above 3.1 above 3 above 2.5.

    A plain string sort puts `gemini-omni-…` at the top and `gemini-3.6` below
    `gemini-3`, so the number is pulled out and compared as one.
    """
    import re

    match = re.match(r"gemini-(\d+)(?:\.(\d+))?", name)
    major = int(match.group(1)) if match else 0
    minor = int(match.group(2)) if match and match.group(2) else 0
    # preview and lite below their stable, full siblings
    rank = ("preview" in name) + ("lite" in name)
    return (-major, -minor, rank, name)


def _client() -> genai.Client:
    # Explicit credentials so the quota project is attached; without it
    # models.list returns 403 even though generate_content works.
    return genai.Client(
        vertexai=True,
        project=config.PROJECT,
        location=config.LOCATION,
        credentials=gcloud.credentials(),
    )


async def list_models() -> list[dict]:
    """Gemini models this project can call, newest-looking first."""
    global _cache
    if _cache and time.monotonic() - _cache[0] < CACHE_SECONDS:
        return _cache[1]

    found: list[dict] = []
    # The client has to outlive the pager. Passing `_client()` straight into the
    # call leaves nothing holding a reference, and the SDK closes its transport
    # when the client is collected — the pager then fails partway through
    # iteration with "Cannot send a request, as the client has been closed."
    client = _client()
    pager = await client.aio.models.list(
        config=types.ListModelsConfig(query_base=True, page_size=100)
    )
    async for model in pager:
        name = (model.name or "").rsplit("/", 1)[-1]
        if not _is_chat_model(name):
            continue
        actions = [a.lower() for a in (model.supported_actions or [])]
        if actions and not any("generatecontent" in a for a in actions):
            continue
        found.append(
            {
                "id": name,
                "label": model.display_name or name,
                "provider": "gemini",
                "input_tokens": model.input_token_limit,
                "output_tokens": model.output_token_limit,
                "thinking": bool(getattr(model, "thinking", False)),
            }
        )

    found.sort(key=lambda m: _version_key(m["id"]))
    # Whatever is configured as the default belongs at the top even if the
    # listing did not return it.
    if not any(m["id"] == config.GEMINI_MODEL for m in found):
        found.insert(0, {"id": config.GEMINI_MODEL, "label": config.GEMINI_MODEL,
                         "provider": "gemini"})
    _cache = (time.monotonic(), found)
    return found


def list_models_sync() -> list[dict]:
    """For the setup check, which runs in a thread."""
    import asyncio

    return asyncio.run(list_models())


class GeminiAdapter:
    provider = "gemini"

    def __init__(self, model: str):
        self.model = model or config.GEMINI_MODEL
        self.client = _client()
        self.config: types.GenerateContentConfig | None = None
        self.contents: list = []

    def configure(self, tools: list[ToolSpec], system: str) -> None:
        declarations = [
            types.FunctionDeclaration(
                name=tool.name,
                description=(tool.description or "")[:1024],
                parameters_json_schema=simplify(tool.schema) or {"type": "object"},
            )
            for tool in tools
        ]
        self.config = types.GenerateContentConfig(
            tools=[types.Tool(function_declarations=declarations)] if declarations else None,
            system_instruction=system,
            temperature=0,
            max_output_tokens=8192,
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
        )

    def load(self, transcript: list[Turn]) -> None:
        contents: list = []
        for turn in transcript:
            role = turn.get("role")
            if role == "user":
                contents.append(
                    types.Content(role="user", parts=[types.Part(text=turn.get("text", ""))])
                )
            elif role == "assistant":
                parts = []
                if turn.get("text"):
                    parts.append(types.Part(text=turn["text"]))
                for call in turn.get("calls") or []:
                    parts.append(
                        types.Part(
                            function_call=types.FunctionCall(
                                name=call["name"], args=call.get("arguments") or {}
                            )
                        )
                    )
                if parts:
                    contents.append(types.Content(role="model", parts=parts))
            elif role == "tool":
                parts = [
                    types.Part.from_function_response(
                        name=result["name"],
                        response=(
                            {"error": result["text"]}
                            if result.get("is_error")
                            else {"result": result["text"]}
                        ),
                    )
                    for result in turn.get("results") or []
                ]
                if parts:
                    contents.append(types.Content(role="user", parts=parts))
        self.contents = contents

    async def step(self, on_text: Callable[[str], Awaitable[None]] | None = None) -> Reply:
        text_parts: list[str] = []
        calls: list[ToolCall] = []
        finish = ""
        usage = None
        collected: list = []

        stream = await self.client.aio.models.generate_content_stream(
            model=self.model, contents=self.contents, config=self.config
        )
        async for chunk in stream:
            if getattr(chunk, "usage_metadata", None):
                usage = {
                    "input": chunk.usage_metadata.prompt_token_count,
                    "output": chunk.usage_metadata.candidates_token_count,
                }
            for candidate in chunk.candidates or []:
                if candidate.finish_reason:
                    finish = candidate.finish_reason.name
                content = candidate.content
                if content is None:
                    continue
                collected.extend(content.parts or [])
                for part in content.parts or []:
                    if part.text:
                        text_parts.append(part.text)
                        if on_text:
                            await on_text(part.text)
                    if part.function_call:
                        calls.append(
                            ToolCall(
                                id=uuid.uuid4().hex[:12],
                                name=part.function_call.name,
                                arguments=dict(part.function_call.args or {}),
                            )
                        )

        if collected:
            self.contents.append(types.Content(role="model", parts=collected))

        return Reply(text="".join(text_parts), calls=calls, finish_reason=finish, usage=usage)

    def record(self, results: list[ToolResult]) -> None:
        # One Content carrying every result of the turn, matching
        # report_agent.py:212-223.
        self.contents.append(
            types.Content(
                role="user",
                parts=[
                    types.Part.from_function_response(
                        name=result.name,
                        response=(
                            {"error": result.text} if result.is_error else {"result": result.text}
                        ),
                    )
                    for result in results
                ],
            )
        )
