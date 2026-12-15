"""Which providers exist, what they can run, and how to build one."""

from __future__ import annotations

import config
from models.base import Adapter, Reply, ToolCall, ToolResult, ToolSpec, Turn  # noqa: F401

PROVIDERS = ("gemini", "claude")


def build(provider: str, model: str) -> Adapter:
    if provider == "claude":
        from models.claude import ClaudeAdapter

        return ClaudeAdapter(model)
    from models.gemini import GeminiAdapter

    return GeminiAdapter(model)


async def catalogue() -> dict:
    """Everything the model picker needs.

    Gemini is listed live from Vertex. Claude cannot be — Vertex has no Models
    API for third-party publishers — so its list is a constant, and a model that
    has not been enabled in Model Garden only fails when it is first called.
    """
    from models import claude as claude_module

    providers = []

    gemini_models: list[dict] = []
    gemini_error = ""
    try:
        from models.gemini import list_models

        gemini_models = await list_models()
    except Exception as err:
        gemini_error = f"{type(err).__name__}: {err}"
        gemini_models = [
            {"id": config.GEMINI_MODEL, "label": config.GEMINI_MODEL, "provider": "gemini"}
        ]

    providers.append(
        {
            "id": "gemini",
            "label": "Gemini on Vertex AI",
            "region": config.LOCATION,
            "models": gemini_models,
            "error": gemini_error,
            "default": config.GEMINI_MODEL,
        }
    )
    providers.append(
        {
            "id": "claude",
            "label": "Claude on Vertex AI Model Garden",
            "region": config.CLAUDE_REGION,
            "models": claude_module.list_models(),
            "error": "",
            "note": "Each model must be enabled in Model Garden for this project.",
            "default": config.CLAUDE_MODEL,
        }
    )
    return {"providers": providers}
