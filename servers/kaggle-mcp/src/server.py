"""Find a dataset on Kaggle and download it.

This is where the data actually is. GitHub has 5G *code*; Kaggle has 5G
*datasets* — network slicing, QoS, coverage, cellular traces — which is what a
question like "is there a 5G database out there" is usually reaching for.

Kaggle's API splits neatly in two, which is what shapes this server:

- **Searching, metadata and file listings need no credentials.** Verified
  against the live API: `/datasets/list`, `/datasets/view` and
  `/datasets/list/{ref}` all answer 200 anonymously.
- **Downloading does not work anonymously** — it 404s. That needs
  `KAGGLE_USERNAME` and `KAGGLE_KEY`, which come from your Kaggle account under
  Settings → API → Create New Token.

So you can browse the whole of Kaggle from a conversation with nothing
configured, and only downloading asks you for something.
"""

from __future__ import annotations

import base64
import io
import json
import os
import pathlib
import re
import urllib.error
import urllib.parse
import urllib.request
import zipfile

from mcp.server.mcpserver import MCPServer
from mcp_types import ToolAnnotations

API = "https://www.kaggle.com/api/v1"

DOWNLOAD_ROOT = pathlib.Path(
    os.environ.get("KAGGLE_DOWNLOAD_ROOT", str(pathlib.Path.home() / "Downloads"))
).expanduser().resolve()

MAX_MB = float(os.environ.get("KAGGLE_MAX_MB", "500"))
TIMEOUT = int(os.environ.get("KAGGLE_TIMEOUT", "600"))

REF = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*$")
KAGGLE_URL = re.compile(
    r"^(?:https?://)?(?:www\.)?kaggle\.com/(?:datasets/)?([A-Za-z0-9][A-Za-z0-9._-]*/"
    r"[A-Za-z0-9][A-Za-z0-9._-]*)/?.*$"
)
SAFE_NAME = re.compile(r"^[A-Za-z0-9._-]{1,64}$")

INSTRUCTIONS = f"""
Search Kaggle for datasets, then download one.

search_datasets needs no credentials. Keep queries short — "5g network slicing"
finds things, a whole sentence does not. Every result carries its size, licence
and usability rating; read them before downloading, and prefer a dataset whose
licence you can actually use.

download_dataset needs KAGGLE_USERNAME and KAGGLE_KEY in .env (Kaggle →
Settings → API → Create New Token). Everything else here works without them.

Downloads land in {DOWNLOAD_ROOT} and nowhere else, and anything over
{MAX_MB:.0f} MB is refused.
""".strip()

server = MCPServer(name="kaggle-mcp", version="1.0.0", instructions=INSTRUCTIONS)

READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=True)


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------


def _credentials() -> tuple[str, str] | None:
    """Username and key, from the environment or ~/.kaggle/kaggle.json."""
    user = os.environ.get("KAGGLE_USERNAME", "").strip()
    key = os.environ.get("KAGGLE_KEY", "").strip()
    if user and key:
        return user, key
    path = pathlib.Path(
        os.environ.get("KAGGLE_CONFIG_DIR", str(pathlib.Path.home() / ".kaggle"))
    ) / "kaggle.json"
    if path.is_file():
        try:
            data = json.loads(path.read_text())
            if data.get("username") and data.get("key"):
                return data["username"], data["key"]
        except (ValueError, OSError):
            pass
    return None


def _request(path: str, *, authenticate: bool = False) -> urllib.request.Request:
    request = urllib.request.Request(f"{API}{path}", headers={"User-Agent": "kaggle-mcp"})
    if authenticate:
        credentials = _credentials()
        if credentials is None:
            raise ValueError(
                "downloading needs Kaggle credentials. Add KAGGLE_USERNAME and "
                "KAGGLE_KEY to your .env (Kaggle → Settings → API → Create New "
                "Token), or drop the downloaded kaggle.json into ~/.kaggle/."
            )
        token = base64.b64encode(":".join(credentials).encode()).decode()
        request.add_header("Authorization", f"Basic {token}")
    return request


def _get_json(path: str, *, authenticate: bool = False):
    try:
        with urllib.request.urlopen(_request(path, authenticate=authenticate), timeout=90) as r:
            return json.load(r)
    except urllib.error.HTTPError as err:
        body = err.read().decode(errors="replace")[:300]
        if err.code in (401, 403):
            raise ValueError(
                f"Kaggle refused the request ({err.code}). Check KAGGLE_USERNAME and "
                "KAGGLE_KEY, and that you have accepted the dataset's terms on the "
                "Kaggle website — some datasets require that once, by hand."
            ) from err
        if err.code == 404:
            raise ValueError(f"Kaggle has no such dataset, or it is private ({body})") from err
        raise ValueError(f"Kaggle said {err.code}: {body}") from err
    except urllib.error.URLError as err:
        raise ValueError(f"cannot reach Kaggle: {err.reason}") from err


def _normalise(ref: str) -> str:
    """`owner/slug` out of a ref or any kaggle.com dataset URL."""
    value = (ref or "").strip()
    if REF.match(value):
        return value
    match = KAGGLE_URL.match(value)
    if match:
        return match.group(1)
    raise ValueError(
        f"{ref!r} is not a Kaggle dataset. Give it as owner/slug, or a "
        "https://www.kaggle.com/datasets/owner/slug URL."
    )


def _mb(value) -> float:
    return (value or 0) / 1024**2


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------


@server.tool(
    title="Search datasets",
    description=(
        "Search Kaggle datasets. Needs no credentials. Returns size, licence, "
        "download count and usability rating for each hit — read the size and "
        "the licence before downloading."
    ),
    annotations=READ_ONLY,
)
def search_datasets(
    query: str, sort: str = "hottest", limit: int = 10, page: int = 1
) -> str:
    terms = (query or "").strip()
    if not terms:
        raise ValueError("query is empty")
    if sort not in ("hottest", "votes", "updated", "active", "published"):
        raise ValueError("sort must be hottest, votes, updated, active or published")

    parameters = urllib.parse.urlencode(
        {"search": terms, "sortBy": sort, "page": max(1, int(page))}
    )
    found = _get_json(f"/datasets/list?{parameters}")
    if not isinstance(found, list):
        found = found.get("datasets", [])
    if not found:
        return (
            f"No datasets match {terms!r}. Kaggle search is keyword-based — try "
            "fewer, plainer words, e.g. '5g network' rather than a question."
        )

    lines = [f"{len(found)} datasets for {terms!r} (page {page}), showing {min(limit, len(found))}:", ""]
    for entry in found[: max(1, min(limit, 50))]:
        lines.append(
            f"  {entry.get('ref')}\n"
            f"      {(entry.get('title') or '')[:70]}\n"
            f"      {_mb(entry.get('totalBytes')):.1f} MB  "
            f"{entry.get('licenseName') or 'licence not stated'}  "
            f"{entry.get('downloadCount') or 0:,} downloads  "
            f"usability {entry.get('usabilityRating') or 0:.2f}"
        )
        if entry.get("subtitle"):
            lines.append(f"      {entry['subtitle'][:110]}")
    lines.append("")
    lines.append('dataset_files("owner/slug") to see what is inside before downloading.')
    return "\n".join(lines)


@server.tool(
    title="Dataset details",
    description="Title, licence, size, owner and rating for one dataset. No credentials needed.",
    annotations=READ_ONLY,
)
def dataset_info(ref: str) -> str:
    slug = _normalise(ref)
    entry = _get_json(f"/datasets/view/{slug}")
    size = _mb(entry.get("totalBytes"))
    lines = [
        f"{slug} — {entry.get('title')}",
        f"  {entry.get('subtitle') or ''}".rstrip(),
        "",
        f"  owner       {entry.get('ownerName')}",
        f"  licence     {entry.get('licenseName') or 'not stated'}",
        f"  size        {size:.1f} MB" + ("   — over the download ceiling" if size > MAX_MB else ""),
        f"  downloads   {entry.get('downloadCount') or 0:,}",
        f"  usability   {entry.get('usabilityRating') or 0:.2f}",
        f"  version     {entry.get('currentVersionNumber')}",
        f"  url         {entry.get('url')}",
    ]
    description = (entry.get("description") or "").strip()
    if description:
        lines += ["", "  " + description[:600].replace("\n", "\n  ")]
    return "\n".join(lines)


@server.tool(
    title="List dataset files",
    description=(
        "The files inside a dataset, with sizes, without downloading it. Needs no "
        "credentials — use it to check a dataset is what you want first."
    ),
    annotations=READ_ONLY,
)
def dataset_files(ref: str) -> str:
    slug = _normalise(ref)
    payload = _get_json(f"/datasets/list/{slug}")
    files = payload.get("datasetFiles") or payload.get("files") or []
    if not files:
        message = payload.get("errorMessage")
        return f"No file listing for {slug}" + (f": {message}" if message else ".")
    lines = [f"{slug} — {len(files)} files:"]
    total = 0
    for entry in files:
        size = entry.get("totalBytes") or 0
        total += size
        lines.append(f"  {(entry.get('name') or '?'):<52} {_mb(size):>9.2f} MB")
    lines.append(f"  {'total':<52} {_mb(total):>9.2f} MB")
    return "\n".join(lines)


@server.tool(
    title="Download a dataset",
    description=(
        f"Download a Kaggle dataset into {DOWNLOAD_ROOT} and unzip it. THIS WRITES "
        f"TO DISK. Needs KAGGLE_USERNAME and KAGGLE_KEY. Refuses datasets over "
        f"{MAX_MB:.0f} MB."
    ),
    annotations=ToolAnnotations(
        read_only_hint=False, destructive_hint=True, idempotent_hint=False, open_world_hint=True
    ),
)
def download_dataset(
    ref: str, name: str | None = None, unzip: bool = True, overwrite: bool = False
) -> str:
    slug = _normalise(ref)

    # Size is checked from metadata first: this is chosen out of a search result,
    # and an unbounded download is the one mistake worth making impossible.
    entry = _get_json(f"/datasets/view/{slug}")
    size = _mb(entry.get("totalBytes"))
    if size > MAX_MB:
        raise ValueError(
            f"{slug} is {size:.0f} MB, over the {MAX_MB:.0f} MB ceiling. "
            "Raise KAGGLE_MAX_MB if you meant it."
        )

    leaf = name or slug.split("/")[1]
    if not SAFE_NAME.match(leaf):
        raise ValueError(f"{leaf!r} is not a usable folder name")

    DOWNLOAD_ROOT.mkdir(parents=True, exist_ok=True)
    destination = (DOWNLOAD_ROOT / leaf).resolve()
    if not destination.is_relative_to(DOWNLOAD_ROOT):
        raise ValueError("the destination would land outside the download root")
    if destination.exists() and not overwrite:
        return (
            f"{destination} already exists. Pass overwrite=true to replace it, "
            "or give a different name."
        )

    request = _request(f"/datasets/download/{slug}", authenticate=True)
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            payload = response.read()
    except urllib.error.HTTPError as err:
        if err.code in (401, 403):
            raise ValueError(
                f"Kaggle refused the download ({err.code}). Either the credentials "
                "are wrong, or this dataset needs its terms accepted once on the "
                f"website first: {entry.get('url')}"
            ) from err
        raise ValueError(f"download failed, Kaggle said {err.code}") from err

    destination.mkdir(parents=True, exist_ok=True)
    written = []
    if unzip and payload[:2] == b"PK":
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            for member in archive.namelist():
                # A zip entry can name ../ — resolve and refuse before writing.
                target = (destination / member).resolve()
                if not target.is_relative_to(destination):
                    raise ValueError(f"the archive tried to write outside its folder: {member}")
                if member.endswith("/"):
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(archive.read(member))
                written.append((member, target.stat().st_size))
    else:
        target = destination / f"{leaf}.zip"
        target.write_bytes(payload)
        written.append((target.name, len(payload)))

    lines = [
        f"Downloaded {slug} to {destination}",
        f"  {len(written)} files, {_mb(sum(s for _, s in written)):.1f} MB on disk",
        f"  licence: {entry.get('licenseName') or 'not stated'}",
        "",
    ]
    for filename, filesize in written[:20]:
        lines.append(f"  {filename:<52} {_mb(filesize):>9.2f} MB")
    if len(written) > 20:
        lines.append(f"  ... and {len(written) - 20} more")
    return "\n".join(lines)


@server.tool(
    title="List downloads",
    description="Datasets downloaded so far, in the download root.",
    annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False),
)
def list_downloads() -> str:
    if not DOWNLOAD_ROOT.exists():
        return f"{DOWNLOAD_ROOT} does not exist yet — nothing downloaded."
    entries = [p for p in DOWNLOAD_ROOT.iterdir() if p.is_dir() and not (p / ".git").exists()]
    if not entries:
        return f"No dataset folders in {DOWNLOAD_ROOT}."
    lines = [str(DOWNLOAD_ROOT)]
    for path in sorted(entries):
        files = [f for f in path.rglob("*") if f.is_file()]
        size = sum(f.stat().st_size for f in files)
        lines.append(f"  {path.name:<40} {len(files):>4} files  {_mb(size):>9.1f} MB")
    return "\n".join(lines)
