"""Claude on Vertex AI Model Garden.

Authentication is your own Google credentials — `AsyncAnthropicVertex` uses ADC,
so there is no Anthropic API key anywhere and nothing new to keep out of the
browser.

Three things differ from the Gemini adapter and are easy to get wrong when
copying it:

1. **No sampling parameters.** Opus 5, Sonnet 5 and the 4.x thinking models
   reject `temperature`, `top_p` and `top_k` outright. The Gemini adapter sends
   `temperature=0`; this one must send nothing.
2. **All tool results go in one user message.** Splitting them into one message
   per result suppresses parallel tool use on the next turn.
3. **`max_tokens` covers thinking and text together**, and thinking is on by
   default on the newest models — so the budget has to be generous, and the
   response has to be streamed.

The model list is a constant because Vertex has no Models API for third-party
publishers: the ids cannot be discovered, only tried. Each has to be enabled in
Model Garden for the project first, and the region that serves them is a
separate setting from `GOOGLE_CLOUD_LOCATION` — `us-central1` may not serve
Claude at all.
"""

from __future__ import annotations

import uuid
from typing import Awaitable, Callable

import anthropic

import config
import gcloud
from models.base import Reply, ToolCall, ToolResult, ToolSpec, Turn

MODELS = [
    {"id": "claude-opus-5", "label": "Claude Opus 5", "thinking": True},
    {"id": "claude-sonnet-5", "label": "Claude Sonnet 5", "thinking": True},
    {"id": "claude-opus-4-8", "label": "Claude Opus 4.8", "thinking": True},
    {"id": "claude-sonnet-4-6", "label": "Claude Sonnet 4.6", "thinking": True},
    {"id": "claude-haiku-4-5", "label": "Claude Haiku 4.5", "thinking": False},
]

MAX_TOKENS = int(__import__("os").environ.get("CLAUDE_MAX_TOKENS", "16000"))


def list_models() -> list[dict]:
    return [
        {**m, "provider": "claude", "needs_enable": True, "region": config.CLAUDE_REGION}
        for m in MODELS
    ]


async def probe(model: str | None = None) -> dict:
    """Try the smallest possible call, and say what stood in the way.

    Worth doing explicitly, because the three ways this fails look nothing alike
    and only one of them is about the model existing:

      404  the region does not serve it — `global` is where Claude lives
      429  RESOURCE_EXHAUSTED, base-model quota is zero until it is granted
      403  the API is off, or this account cannot use the project
    """
    name = model or config.CLAUDE_MODEL
    client = anthropic.AsyncAnthropicVertex(
        project_id=config.PROJECT, region=config.CLAUDE_REGION, credentials=gcloud.credentials()
    )
    try:
        await client.messages.create(
            model=name, max_tokens=1, messages=[{"role": "user", "content": "hi"}]
        )
        return {"ok": True, "model": name, "detail": f"{name} answered in {config.CLAUDE_REGION}"}
    except Exception as err:
        status = getattr(err, "status_code", None)
        message = str(err)
        if status == 429 or "RESOURCE_EXHAUSTED" in message:
            base = ""
            if "base model:" in message:
                base = message.split("base model:", 1)[1].split(".")[0].strip()
            return {
                "ok": False, "model": name, "reason": "quota",
                "detail": f"quota for {base or 'this base model'} is zero in {config.PROJECT}",
                "fix": "Vertex AI → Model Garden → the Claude model → Enable, then request "
                       "quota for global_online_prediction_requests_per_base_model",
            }
        if status == 404 or "was not found" in message:
            return {
                "ok": False, "model": name, "reason": "region",
                "detail": f"{name} is not served from {config.CLAUDE_REGION}",
                "fix": "set CLAUDE_VERTEX_REGION=global (Claude on Vertex is served there)",
            }
        return {
            "ok": False, "model": name, "reason": "other",
            "detail": message[:300],
            "fix": "gcloud services enable aiplatform.googleapis.com",
        }
    finally:
        await client.close()


def probe_sync(model: str | None = None) -> dict:
    import asyncio

    return asyncio.run(probe(model))


class ClaudeAdapter:
    provider = "claude"

    def __init__(self, model: str):
        self.model = model or config.CLAUDE_MODEL
        self.client = anthropic.AsyncAnthropicVertex(
            project_id=config.PROJECT,
            region=config.CLAUDE_REGION,
            credentials=gcloud.credentials(),
        )
        self.tools: list[dict] = []
        self.system: str = ""
        self.messages: list[dict] = []

    def configure(self, tools: list[ToolSpec], system: str) -> None:
        self.system = system
        self.tools = [
            {
                "name": tool.name,
                "description": (tool.description or "")[:1024],
                "input_schema": tool.schema or {"type": "object", "properties": {}},
            }
            for tool in tools
        ]

    def load(self, transcript: list[Turn]) -> None:
        messages: list[dict] = []
        for turn in transcript:
            role = turn.get("role")
            if role == "user":
                messages.append({"role": "user", "content": turn.get("text", "")})
            elif role == "assistant":
                blocks: list[dict] = []
                if turn.get("text"):
                    blocks.append({"type": "text", "text": turn["text"]})
                for call in turn.get("calls") or []:
                    blocks.append(
                        {
                            "type": "tool_use",
                            "id": call["id"],
                            "name": call["name"],
                            "input": call.get("arguments") or {},
                        }
                    )
                if blocks:
                    messages.append({"role": "assistant", "content": blocks})
            elif role == "tool":
                blocks = [
                    {
                        "type": "tool_result",
                        "tool_use_id": result["call_id"],
                        "content": result["text"],
                        "is_error": bool(result.get("is_error")),
                    }
                    for result in turn.get("results") or []
                ]
                if blocks:
                    messages.append({"role": "user", "content": blocks})
        self.messages = messages

    async def step(self, on_text: Callable[[str], Awaitable[None]] | None = None) -> Reply:
        kwargs = {
            "model": self.model,
            "max_tokens": MAX_TOKENS,
            "messages": self.messages,
        }
        if self.system:
            kwargs["system"] = self.system
        if self.tools:
            kwargs["tools"] = self.tools
        # Deliberately no temperature / top_p / top_k: the current models 400 on them.

        text_parts: list[str] = []
        async with self.client.messages.stream(**kwargs) as stream:
            async for chunk in stream.text_stream:
                text_parts.append(chunk)
                if on_text:
                    await on_text(chunk)
            message = await stream.get_final_message()

        if message.stop_reason == "refusal":
            return Reply(
                text="(the model declined to continue with this request)",
                finish_reason="refusal",
            )

        # The whole content block list goes back, not just the text — dropping
        # tool_use blocks here would lose the ids the results have to match.
        self.messages.append({"role": "assistant", "content": message.content})

        calls = [
            ToolCall(id=block.id or uuid.uuid4().hex[:12], name=block.name, arguments=dict(block.input or {}))
            for block in message.content
            if block.type == "tool_use"
        ]
        usage = None
        if message.usage:
            usage = {"input": message.usage.input_tokens, "output": message.usage.output_tokens}

        return Reply(
            text="".join(text_parts),
            calls=calls,
            finish_reason=message.stop_reason or "",
            usage=usage,
        )

    def record(self, results: list[ToolResult]) -> None:
        # One user message carrying every result. Splitting them suppresses
        # parallel tool use on the following turn.
        self.messages.append(
            {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": result.call_id,
                        "content": result.text,
                        "is_error": result.is_error,
                    }
                    for result in results
                ],
            }
        )
