# mermaid-mcp

An MCP server that renders Mermaid.js diagrams to image files in a charts folder and
returns the PNG inline so the client can display it.

Rendering is fully local: a headless Chromium (Puppeteer) runs the real Mermaid.js
library, so every diagram type Mermaid supports works — flowchart, sequence, class,
state, ER, gantt, pie, mindmap, timeline, gitGraph, C4, quadrant, sankey, xychart, and
the rest.

## Install

```bash
npm install
```

Chromium is downloaded on first install. If npm blocked the postinstall script, fetch it
explicitly:

```bash
npx puppeteer browsers install chrome
```

To use a browser you already have, set `PUPPETEER_EXECUTABLE_PATH` instead.

## Two ways to run it

**Stdio** (default) — the client spawns the server as a child process. This is what
Claude Code, Cursor's command form, and the Python sample use.

```bash
npm start
```

**Streamable HTTP** — the server listens on a URL, for clients that ask for an endpoint
instead of a command (the llama.cpp Web UI's "Add MCP Server" dialog, or anything on
another machine).

```bash
npm run start:http
```

Listens on `http://127.0.0.1:8765/mcp`, with `/health` alongside it. Configure with
`MERMAID_HTTP_PORT`, `MERMAID_HTTP_HOST`, `MERMAID_HTTP_PATH`, `MERMAID_ALLOWED_HOSTS`.

Each MCP session gets its own server instance; the headless browser is shared across
them. Requests whose `Origin` or `Host` is not in `MERMAID_ALLOWED_HOSTS` (default
`127.0.0.1,localhost`) are refused with 403, so a page on another site cannot drive the
server just because it is bound to localhost.

## Register the server

Claude Code, from any directory:

```bash
claude mcp add mermaid --scope user -- node "<repo-root>/servers/mermaid-mcp/src/index.js"
```

Or by hand, in `.mcp.json` / `claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "mermaid": {
      "command": "node",
      "args": ["<repo-root>/servers/mermaid-mcp/src/index.js"],
      "env": {
        "MERMAID_CHARTS_DIR": "<repo-root>/servers/mermaid-mcp/charts"
      }
    }
  }
}
```

## "Visualize with Mermaid"

Say it in chat and the assistant calls `visualize` with your words. The server matches
the request against all 29 diagram types:

- **Clear enough** — it names the type and hands back that type's syntax, the assistant
  writes the diagram and calls `visualize` again with `code` to render it.
- **Ambiguous** — it returns the 5 best-fitting types and *you* choose. On clients that
  support MCP elicitation the choice appears as a prompt; on the rest the assistant asks
  you the same question in chat. Either way the server never guesses for you.

```
you:    visualize this
server: "visualize this" is ambiguous — 5 diagram types could fit:
        1. Flowchart — steps, branches and decisions in a process or system.
        2. Sequence diagram — ordered messages between participants over time.
        3. Class diagram — types, fields, methods and inheritance.
        4. State diagram — the states something can be in.
        5. Entity relationship diagram — tables and how records relate.
```

Scoring is keyword-based: terms that single out one type (`schema`, `handshake`,
`fishbone`) count triple, supporting terms count once, and naming a type outright always
wins. A pick is only made when the leader clears the runner-up by a margin — otherwise
you get the list.

## Tools

| Tool | Purpose |
| --- | --- |
| `visualize` | Pick a diagram type for a request (or offer 5 choices), then render it |
| `suggest_diagram` | Rank diagram types for a request without rendering |
| `list_diagram_types` | All 29 types, what each is for, and starter syntax |
| `render_chart` | Render Mermaid source to an image, save it, show it inline |
| `render_chart_file` | Render a single `.mmd` / `.mermaid` file from disk |
| `render_folder` | Render every Mermaid file in a folder, one image per diagram |
| `list_charts` | List sources and rendered charts in a folder |
| `show_chart` | Redisplay an image that was already rendered |
| `validate_chart` | Check syntax without writing a file |

Shared render options: `name`, `format` (`png` \| `svg` \| `pdf`), `theme` (`default`,
`dark`, `forest`, `neutral`, `base`), `background` (any CSS colour or `transparent`),
`width`, `height`, `scale`, `outputDir`, `overwrite`, and `config` for extra Mermaid
config (e.g. `{"look": "handDrawn"}`).

Files land in the charts folder. Without `overwrite`, an existing name gets a timestamp
suffix rather than being replaced. PNGs are returned inline (up to
`MERMAID_MAX_INLINE_BYTES`); SVGs come back as markup; PDFs are path-only.

## Configuration

| Variable | Default | Meaning |
| --- | --- | --- |
| `MERMAID_OUTPUT` | `file` | `code` returns a ```mermaid block instead of writing a PNG |
| `MERMAID_CHARTS_DIR` | `<this folder>/charts` | Where charts are written |
| `MERMAID_MAX_INLINE_BYTES` | `4000000` | Above this, return the path only |
| `MERMAID_BROWSER_IDLE_MS` | `120000` | Idle time before the shared browser closes |
| `PUPPETEER_EXECUTABLE_PATH` | — | Use an existing Chrome/Chromium binary |

The browser is launched lazily, reused across renders, and shut down after the idle
window — the first chart takes about a second longer than the ones after it.

## Output modes

**`file`** (default) — renders through headless Chromium, writes a PNG to the charts
folder, returns the path plus the image inline. Right for clients that display MCP image
content, or when you want the file on disk.

**`code`** — returns the diagram as a ```mermaid fenced block and writes nothing. Right
for chat UIs that render Mermaid themselves (the llama.cpp Web UI does), where a saved
PNG is just clutter the user never sees. Chromium is never launched, so calls take
milliseconds instead of seconds.

```bash
MERMAID_OUTPUT=code npm run start:http
```

Tool descriptions and server instructions change with the mode, so the model is told
which one it is talking to.

## Diagram types

All 29 types this Mermaid build (11.16) supports, each with a starter template that is
verified to render:

| | | |
| --- | --- | --- |
| `flowchart` | `sequence` | `class` |
| `state` | `er` | `journey` |
| `gantt` | `pie` | `quadrant` |
| `requirement` | `gitgraph` | `c4` |
| `mindmap` | `timeline` | `sankey` |
| `xychart` | `block` | `packet` |
| `kanban` | `architecture` | `radar` |
| `treemap` | `venn` | `cynefin` |
| `ishikawa` | `swimlane` | `wardley` |
| `railroad` | `zenuml` | |

`list_diagram_types` with an `id` prints any one of them in full.

## Verify

```bash
npm run smoke
```

Starts the server over stdio and exercises every tool — including both branches of the
choice flow, with and without client elicitation support.

```bash
npm run smoke:http
```

Starts the HTTP server, drives it over the network with a real MCP client, and checks
concurrent sessions and rejection of foreign origins.

```bash
npm run check-catalog
```

Renders all 29 starter templates so a broken one never reaches a user.
