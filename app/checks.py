"""What is and is not set up, with the command that fixes each gap.

Local checks are cheap and run on every page load. The Google ones need
credentials and a round trip, so they run only when asked for.
"""

from __future__ import annotations

import pathlib
import shutil
import subprocess

import config


def _item(id: str, label: str, state: str, detail: str, fix: str = "", cwd: str = "") -> dict:
    return {"id": id, "label": label, "state": state, "detail": detail, "fix": fix, "cwd": cwd}


def local(env, registry) -> list[dict]:
    items = []

    if config.VENV_PY.exists():
        result = subprocess.run(
            [str(config.VENV_PY), "-c", "import mcp, openpyxl, google.auth, uvicorn, starlette"],
            capture_output=True,
            text=True,
            timeout=60,
        )
        if result.returncode == 0:
            items.append(_item("venv", "Python environment", "ok", "servers/sql-report-mcp/.venv"))
        else:
            last = (result.stderr.strip().splitlines() or ["import failed"])[-1]
            items.append(
                _item("venv", "Python environment", "fail", last,
                      "python3 -m venv .venv && .venv/bin/pip install -r requirements.txt",
                      "servers/sql-report-mcp")
            )
    else:
        items.append(
            _item("venv", "Python environment", "fail", "no virtualenv", "./start.sh")
        )

    for name, why in (("node", "stdio servers launched with node"),
                      ("npx", "catalogue servers published on npm"),
                      ("uvx", "catalogue servers published on PyPI")):
        found = shutil.which(name)
        items.append(
            _item(
                name,
                name,
                "ok" if found else "warn",
                found or f"not on PATH — {why} cannot start",
                "" if found else ("install Node 20+" if name != "uvx" else "install uv (astral.sh/uv)"),
            )
        )

    adc = pathlib.Path.home() / ".config" / "gcloud" / "application_default_credentials.json"
    items.append(
        _item(
            "adc",
            "Google credentials",
            "ok" if adc.exists() else "fail",
            "application_default_credentials.json found" if adc.exists()
            else "no Application Default Credentials — no model and no BigQuery",
            "gcloud auth application-default login",
        )
    )

    warning = env.insecure_mode()
    names = env.names
    items.append(
        _item(
            "env",
            ".env",
            "warn" if warning else ("ok" if names else "warn"),
            warning or (f"{len(names)} variables: {', '.join(names[:6])}" if names
                        else f"no {config.ENV_FILE.name} yet — needed only for servers that take a token"),
            f"chmod 600 {config.ENV_FILE}" if warning else "",
        )
    )

    enabled = [s for s in registry.specs() if s.enabled]
    running = registry.running_count()
    items.append(
        _item(
            "servers",
            "MCP servers",
            "ok" if enabled else "warn",
            f"{len(enabled)} enabled, {running} running, "
            f"{len(registry.specs())} in the catalogue"
            if enabled else "none enabled yet",
        )
    )
    return items


def cloud() -> list[dict]:
    """Reachability of the two Google services the app depends on."""
    if not config.PROJECT:
        return [
            _item(
                "project",
                "Google Cloud project",
                "fail",
                "GOOGLE_CLOUD_PROJECT is not set",
                "export GOOGLE_CLOUD_PROJECT=your-project-id",
            )
        ]
    items = []
    try:
        import sys

        sys.path.insert(0, str(config.SHARED))
        from bqcore import bq

        datasets = bq.list_datasets()
        items.append(
            _item("bigquery", f"BigQuery · {config.PROJECT}", "ok",
                  f"{len(datasets)} datasets: {', '.join(datasets[:8])}" if datasets
                  else "reachable, no datasets yet")
        )
    except Exception as err:
        items.append(
            _item("bigquery", f"BigQuery · {config.PROJECT}", "fail", str(err)[:300],
                  "gcloud auth application-default login")
        )

    try:
        from models import gemini

        names = gemini.list_models_sync()
        items.append(
            _item("vertex", f"Gemini · {config.LOCATION}", "ok",
                  f"{len(names)} models available")
        )
    except Exception as err:
        items.append(
            _item("vertex", f"Gemini · {config.LOCATION}", "fail", str(err)[:300],
                  "gcloud services enable aiplatform.googleapis.com")
        )

    # Claude is worth a real call rather than an assumption: the model list is a
    # constant, so nothing else would notice that the project has no quota for
    # it until the first message failed mid-conversation.
    try:
        from models import claude

        result = claude.probe_sync()
        items.append(
            _item(
                "claude",
                f"Claude · Model Garden ({config.CLAUDE_REGION})",
                "ok" if result["ok"] else "warn",
                result["detail"],
                result.get("fix", ""),
            )
        )
    except Exception as err:
        items.append(
            _item("claude", f"Claude · Model Garden ({config.CLAUDE_REGION})", "warn",
                  str(err)[:300])
        )
    return items


def report(env, registry, *, deep: bool = False) -> dict:
    items = local(env, registry)
    if deep:
        items += cloud()
    states = [i["state"] for i in items]
    overall = "fail" if "fail" in states else ("warn" if "warn" in states else "ok")
    return {"items": items, "overall": overall}
