# github-mcp

Find a repository on GitHub and clone it.

The catalogue already had a GitHub server for issues and pull requests, and a
`git` server for reading a repository already on disk. Neither could answer *"is
there a project like this, and can I have a copy?"* — searching needs the search
API, and nothing anywhere had a `clone`.

## Tools

| Tool | |
| --- | --- |
| `search_repositories` | GitHub search, with stars, size in MB, language and licence per hit |
| `repository_info` | One repository in detail — size, licence, topics, default branch |
| `clone_repository` | Clone into the clone root. **Writes to disk** |
| `list_clones` | What has been cloned so far |

## No token needed

GitHub allows unauthenticated search at 10 requests a minute, which is plenty
for a conversation. `GITHUB_TOKEN` is used when set and never required — unlike
the `github` catalogue entry, which cannot start without one.

## What cloning is allowed to do

Cloning writes to disk and fetches from the network, so it is fenced in four
ways:

- **One destination.** `GIT_CLONE_ROOT`, default `~/Downloads`. Every path is
  resolved and checked against it, so `name: "../escape"` is refused.
- **github.com only.** Whatever arrives — `owner/name`, a URL, a `.git` suffix —
  is normalised to `owner/name` and anything else is refused, so a crafted URL
  cannot point the clone at another host.
- **A size ceiling.** The repository's size is read from the API *before*
  anything is fetched and refused over `GIT_CLONE_MAX_MB` (500). The model is
  picking this out of a search result, and `torvalds/linux` is one plausible
  choice away — it comes back as "6172 MB, over the 500 MB ceiling".
- **Shallow, and confirmed.** `--depth 1` unless asked otherwise, and the tool is
  annotated `destructive_hint`, so the chat stops and asks before it runs.

## Search syntax matters

GitHub search is keyword-based, and a model's first instinct is a sentence.
`"5G core network database schema"` returns nothing useful; `topic:5g`,
`language:SQL`, `stars:>50` and `in:name,description` do the work. The server's
`instructions` say so, and an empty result set repeats the advice with examples —
which is what makes the model's second attempt land.

## Install

No install of its own. It runs on `../sql-report-mcp/.venv` and needs `git` on
the PATH.

```bash
../sql-report-mcp/.venv/bin/python src/index.py
```

## Configuration

| Variable | Default | |
| --- | --- | --- |
| `GIT_CLONE_ROOT` | `~/Downloads` | The only directory clones may land in |
| `GIT_CLONE_MAX_MB` | `500` | Refuse repositories larger than this |
| `GIT_CLONE_TIMEOUT` | `600` | Seconds before a clone is given up on |
| `GITHUB_TOKEN` | *(unset)* | Optional; raises the search rate limit |
