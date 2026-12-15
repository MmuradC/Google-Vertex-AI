"""Find a repository on GitHub and clone it.

The catalogue already had a GitHub server for issues and pull requests, and the
`git` server for reading a repository that is already on disk. Neither can answer
"is there a project like this, and can I have a copy?" — searching needs the
search API, and nothing anywhere had a `clone`. That gap is what this fills.

Search works without a token: GitHub allows unauthenticated search at a lower
rate limit, which is plenty for a conversation. `GITHUB_TOKEN` is used if it is
set and never required.

Cloning writes to disk and fetches from the network, so it is fenced in:

- one destination root, `GIT_CLONE_ROOT`, and a resolved path that must stay
  inside it;
- github.com only, `owner/name` normalised out of whatever form arrives, so a
  crafted URL cannot point the clone at another host;
- the repository's size is checked against `GIT_CLONE_MAX_MB` before anything is
  fetched, because the model is choosing this from a search result and a 4 GB
  monorepo is one plausible click away;
- shallow by default, and annotated destructive so the chat asks first.
"""

from __future__ import annotations

import json
import os
import pathlib
import re
import shutil
import subprocess
import urllib.error
import urllib.parse
import urllib.request

from mcp.server.mcpserver import MCPServer
from mcp_types import ToolAnnotations

API = "https://api.github.com"

CLONE_ROOT = pathlib.Path(
    os.environ.get("GIT_CLONE_ROOT", str(pathlib.Path.home() / "Downloads"))
).expanduser().resolve()

MAX_CLONE_MB = float(os.environ.get("GIT_CLONE_MAX_MB", "500"))
CLONE_TIMEOUT = int(os.environ.get("GIT_CLONE_TIMEOUT", "600"))

# owner/name, or any github.com URL carrying one.
REPO = re.compile(r"^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$")
GITHUB_URL = re.compile(
    r"^(?:https?://)?(?:www\.)?github\.com/([A-Za-z0-9._-]+/[A-Za-z0-9._-]+?)(?:\.git)?/?$"
)
SAFE_NAME = re.compile(r"^[A-Za-z0-9._-]{1,64}$")

INSTRUCTIONS = f"""
Search GitHub, then clone what you find.

search_repositories takes GitHub's own search syntax, so qualifiers work:
`topic:5g`, `language:SQL`, `stars:>50`, `in:name,description`. Short queries
beat sentences — "5g kpi in:name,description" finds things, "is there a project
about 5G KPIs" finds nothing.

Every result carries the repository's size and licence. Read them before
cloning: clone_repository refuses anything over {MAX_CLONE_MB:.0f} MB, and a
repository with no licence is one nobody has given permission to reuse.

Clones land in {CLONE_ROOT} and nowhere else. Shallow by default — pass
depth=0 only if the history is the point.
""".strip()

server = MCPServer(name="github-mcp", version="1.0.0", instructions=INSTRUCTIONS)

READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=True)


# ---------------------------------------------------------------------------
# GitHub API
# ---------------------------------------------------------------------------


def _headers() -> dict[str, str]:
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "github-mcp",
    }
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _get(path: str) -> dict:
    request = urllib.request.Request(f"{API}{path}", headers=_headers())
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return json.load(response)
    except urllib.error.HTTPError as err:
        body = err.read().decode(errors="replace")
        try:
            message = json.loads(body).get("message", body[:300])
        except ValueError:
            message = body[:300]
        if err.code == 403 and "rate limit" in message.lower():
            raise ValueError(
                "GitHub rate-limited this search. Unauthenticated search allows "
                "10 requests a minute; wait, or set GITHUB_TOKEN in .env to raise it."
            ) from err
        raise ValueError(f"GitHub said {err.code}: {message}") from err
    except urllib.error.URLError as err:
        raise ValueError(f"cannot reach GitHub: {err.reason}") from err


def _normalise(repo: str) -> str:
    """`owner/name` out of whatever form arrived. Refuses anything not GitHub."""
    value = (repo or "").strip()
    if REPO.match(value):
        return value
    match = GITHUB_URL.match(value)
    if match:
        return match.group(1)
    raise ValueError(
        f"{repo!r} is not a GitHub repository. Give it as owner/name, or a "
        "https://github.com/owner/name URL."
    )


def _describe(entry: dict) -> str:
    licence = (entry.get("license") or {}).get("spdx_id") or "no licence"
    return (
        f"  {entry['full_name']}\n"
        f"      {entry['stargazers_count']:,}★  {entry.get('size', 0) / 1024:.1f} MB  "
        f"{entry.get('language') or 'n/a'}  {licence}  "
        f"updated {(entry.get('pushed_at') or '')[:10]}\n"
        f"      {(entry.get('description') or '(no description)')[:150]}"
    )


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------


@server.tool(
    title="Search repositories",
    description=(
        "Search GitHub for repositories. Supports GitHub's search qualifiers "
        "(topic:, language:, stars:>N, in:name,description). Returns stars, size "
        "in MB, language and licence for each hit — read the size before cloning."
    ),
    annotations=READ_ONLY,
)
def search_repositories(
    query: str,
    language: str | None = None,
    min_stars: int = 0,
    sort: str = "stars",
    limit: int = 10,
) -> str:
    terms = (query or "").strip()
    if not terms:
        raise ValueError("query is empty")
    if language:
        terms += f" language:{language}"
    if min_stars:
        terms += f" stars:>={int(min_stars)}"
    if sort not in ("stars", "forks", "updated", "help-wanted-issues", "best-match"):
        raise ValueError("sort must be stars, forks, updated or best-match")

    parameters = {"q": terms, "per_page": str(max(1, min(limit, 25)))}
    if sort != "best-match":
        parameters["sort"] = sort
    result = _get("/search/repositories?" + urllib.parse.urlencode(parameters))

    total = result.get("total_count", 0)
    items = result.get("items", [])
    if not items:
        return (
            f"No repositories match {terms!r}.\n"
            "GitHub search is keyword-based — try fewer words and a qualifier, "
            "e.g. `5g kpi in:name,description` or `topic:5g language:SQL`."
        )
    lines = [f"{total:,} repositories match {terms!r}. Top {len(items)}:", ""]
    lines.extend(_describe(entry) for entry in items)
    lines.append("")
    lines.append("clone_repository(\"owner/name\") to take a copy.")
    return "\n".join(lines)


@server.tool(
    title="Repository details",
    description="Size, licence, topics, default branch and clone URL for one repository.",
    annotations=READ_ONLY,
)
def repository_info(repo: str) -> str:
    entry = _get(f"/repos/{_normalise(repo)}")
    size_mb = entry.get("size", 0) / 1024
    lines = [
        entry["full_name"],
        f"  {entry.get('description') or '(no description)'}",
        "",
        f"  stars     {entry['stargazers_count']:,}   forks {entry['forks_count']:,}",
        f"  size      {size_mb:.1f} MB"
        + ("  — over the clone ceiling" if size_mb > MAX_CLONE_MB else ""),
        f"  licence   {(entry.get('license') or {}).get('spdx_id') or 'none — no reuse rights granted'}",
        f"  language  {entry.get('language') or 'n/a'}",
        f"  branch    {entry.get('default_branch')}",
        f"  updated   {(entry.get('pushed_at') or '')[:10]}",
        f"  clone     {entry.get('clone_url')}",
    ]
    if entry.get("topics"):
        lines.append(f"  topics    {', '.join(entry['topics'])}")
    if entry.get("archived"):
        lines.append("  ARCHIVED — read-only upstream")
    return "\n".join(lines)


@server.tool(
    title="Clone a repository",
    description=(
        f"Clone a GitHub repository into {CLONE_ROOT}. THIS WRITES TO DISK and "
        f"downloads from the network. Refuses repositories over {MAX_CLONE_MB:.0f} MB. "
        "Shallow by default (depth=1); pass depth=0 for the full history."
    ),
    annotations=ToolAnnotations(
        read_only_hint=False, destructive_hint=True, idempotent_hint=False, open_world_hint=True
    ),
)
def clone_repository(
    repo: str, name: str | None = None, depth: int = 1, overwrite: bool = False
) -> str:
    full = _normalise(repo)
    if shutil.which("git") is None:
        raise ValueError("git is not installed")

    entry = _get(f"/repos/{full}")
    size_mb = entry.get("size", 0) / 1024
    if size_mb > MAX_CLONE_MB:
        raise ValueError(
            f"{full} is {size_mb:.0f} MB, over the {MAX_CLONE_MB:.0f} MB ceiling. "
            "Raise GIT_CLONE_MAX_MB if you meant it."
        )

    leaf = name or full.split("/")[1]
    if not SAFE_NAME.match(leaf):
        raise ValueError(f"{leaf!r} is not a usable folder name")

    CLONE_ROOT.mkdir(parents=True, exist_ok=True)
    destination = (CLONE_ROOT / leaf).resolve()
    if not destination.is_relative_to(CLONE_ROOT):
        raise ValueError("the destination would land outside the clone root")

    if destination.exists():
        if not overwrite:
            return (
                f"{destination} already exists. Pass overwrite=true to replace it, "
                "or give a different name."
            )
        shutil.rmtree(destination)

    command = ["git", "clone", "--quiet"]
    if depth and depth > 0:
        command += ["--depth", str(int(depth))]
    command += [entry["clone_url"], str(destination)]

    done = subprocess.run(command, capture_output=True, text=True, timeout=CLONE_TIMEOUT)
    if done.returncode != 0:
        detail = (done.stderr or done.stdout or "").strip().splitlines()[-3:]
        raise ValueError(f"git clone failed: {' / '.join(detail) or 'unknown error'}")

    on_disk = sum(f.stat().st_size for f in destination.rglob("*") if f.is_file())
    files = sum(1 for f in destination.rglob("*") if f.is_file())
    licence = (entry.get("license") or {}).get("spdx_id") or "none"
    return "\n".join(
        [
            f"Cloned {full} to {destination}",
            f"  {files:,} files, {on_disk / 1024**2:.1f} MB on disk"
            + ("  (shallow, depth 1)" if depth and depth > 0 else "  (full history)"),
            f"  licence: {licence}",
        ]
    )


@server.tool(
    title="List clones",
    description="Repositories cloned so far, in the clone root.",
    annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False),
)
def list_clones() -> str:
    if not CLONE_ROOT.exists():
        return f"{CLONE_ROOT} does not exist yet — nothing cloned."
    found = [p for p in CLONE_ROOT.iterdir() if (p / ".git").exists()]
    if not found:
        return f"No clones in {CLONE_ROOT}."
    lines = [str(CLONE_ROOT)]
    for path in sorted(found):
        size = sum(f.stat().st_size for f in path.rglob("*") if f.is_file())
        origin = ""
        try:
            origin = subprocess.run(
                ["git", "-C", str(path), "remote", "get-url", "origin"],
                capture_output=True, text=True, timeout=15,
            ).stdout.strip()
        except Exception:
            pass
        lines.append(f"  {path.name:<34} {size / 1024**2:>7.1f} MB  {origin}")
    return "\n".join(lines)
