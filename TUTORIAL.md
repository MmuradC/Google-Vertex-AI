# How to use this

A model from Vertex AI, talking to whatever MCP servers you switch on. This
walks through it from a cold start.

## 1. Start it

```bash
./start.sh
```

It installs anything missing and opens <http://127.0.0.1:8700>. Re-running it is
safe — every step checks before it does anything.

## 2. Sign in to Google

Nothing will answer until you do this, and it is the one step the app cannot do
for you — it opens a browser for consent:

```bash
gcloud auth application-default login
```

Then look at the **Setup** panel at the bottom-left. Five dots; all of them
should be green or amber. If **Google credentials** is red, the sign-in did not
take. Press **Check Google Cloud** in that dialog to test BigQuery and Vertex AI
for real.

## 3. Make room

Both side panels get out of the way and resize.

- The **☰** on the left of the model pickers hides the conversation rail; the
  **☰** on the right hides the MCP panel. Either one brings its panel back.
- **Drag the thin strip** between a panel and the chat to resize it. It lights
  up blue when you are over it. **Double-click** the strip to go back to the
  width it shipped with.
- The strip also takes the keyboard: tab to it, then **← →** to nudge (hold
  shift for bigger steps), **Enter** to collapse.

Widths and open/closed are remembered, per browser. Below 1000px wide the panels
overlay the chat instead of squeezing it, and both start closed.

## 4. Pick a model

Top of the chat, two dropdowns.

- **Gemini on Vertex AI** — the list is read live from your project, so whatever
  is there is what you can pick. The number beside each is its context window.
- **Claude on Vertex AI Model Garden** — a fixed list, because Vertex has no
  models API for third-party publishers. Each one has to be enabled in Model
  Garden for your project first, and if the region is wrong you will get a
  *not found* error. That region is `CLAUDE_VERTEX_REGION`, default `global`;
  `us-east5` is the usual second try.

You can change model in the middle of a conversation. The history is kept in a
form that belongs to no provider, so the next turn is rebuilt for whichever one
you just picked.

## 5. Switch on the tools you want

The right-hand panel is the catalogue: nineteen servers in eight categories.
Four are on already and need no download — `sql-report`, `bigquery`, `excel` and
`mermaid`, all from this repo. The rest are fetched by `npx` or `uvx` the first
time you enable them, so the first start takes a few seconds.

Each card gives you:

- a **switch** — on means its tools reach the model on your next message
- **tools** — everything that server exposes, with a `destructive` or `read-only`
  badge where the server declares one
- **restart** — for when a server wedges
- a **token chip** like `GITHUB_TOKEN ✓` or `GITHUB_TOKEN missing`

The header shows what the model can currently see: *"4 servers · 31 tools"*.

Two are worth knowing about because they need nothing configured:

- **github-search** searches GitHub with no token and clones what it finds.
- **kaggle** searches Kaggle datasets, reads their licences and lists their files
  with no credentials at all. Only *downloading* needs `KAGGLE_USERNAME` and
  `KAGGLE_KEY` (Kaggle → Settings → API).

Both write only into your Downloads folder, ask before they do, and refuse
anything over 500 MB.

Turning things off matters as much as turning them on. Every enabled tool is
described to the model on every turn, so a dozen servers is a lot of context
spent before you have asked anything.

## 6. Ask for something

```
Hangi tablolar var, hepsini listele
```

You will see the model's text stream in, then a card per tool call. Click a card
to open it — the arguments went in at the top, what came back is underneath.
Images come back inline; files become download links.

Every code block in an answer carries a **Kopyala** button in its top-left
corner. A ```mermaid block is also **drawn**: you get the diagram, and **Kod**
switches to the source and back. If a diagram does not parse, the block says so
and shows the source rather than leaving an empty frame.

Diagrams never become image files unless you ask for one. The model is told to
write a mermaid block, the page draws it with Mermaid.js served from this repo —
no network, no Chromium, no waiting. The mermaid MCP server is set to the same
mode: it returns diagram source in milliseconds instead of rendering a PNG. Ask
for "a PNG file" and it will change tack; otherwise nothing is written to disk.

Whatever a tool produces — an image, a file link, a diagram — appears **under its
card without opening it**. The card itself stays collapsed over the raw text and
the arguments, which are there for when something looks wrong.

Three more worth trying, in order of how much they exercise:

```
5G oturum kurulum akışını mermaid ile çiz
warehouse'daki 2 numaralı sorguyu çalıştır
son 30 günde bölge bazında ortalama gecikme raporu, excel olarak ver
```

The last one walks the whole `sql-report` pipeline — schema search, column
profiling, a cleaning plan, a priced query — and hands back a workbook. It is
the slowest and the most worth watching.

## 7. Two things that will interrupt you

**A question from a server.** Ask for a diagram without saying which kind, and
`mermaid` will stop and ask rather than guess — five options, in a card, in the
conversation. Pick one and the tool call finishes. This is the MCP *elicitation*
capability; the app advertises it, which is why the server bothers to ask.

**A confirmation.** Before a tool that changes something — writing a file,
running `run_warehouse_script` — you get an **Allow / Deny** card. Deny is not a
dead end: the model is told you declined and usually adapts. You can set this
per server to *every tool*, *tools that change something* (the default), or
*never*.

## 8. Add your own MCP server

**Add your own** tab. Two shapes:

- **Run a command** — pick from `npx`, `uvx`, `uv`, `node`, `python3`, `docker`,
  or give an absolute path to a script inside this repo. Arguments go one per
  line.
- **Connect to a URL** — streamable HTTP or SSE, `https://` or loopback.

A worked example, the Playwright server:

```
Id           playwright
Connection   Run a command (stdio)
Command      npx
Arguments    -y
             @playwright/mcp@latest
```

Add it, and its tools are in the next message you send.

### Secrets

You never type a token into the browser. Put it in `.env` at the repo root:

```bash
cp .env.example .env && chmod 600 .env
```

```
GITHUB_TOKEN=ghp_your_token_here
```

and reference it in the spec as `${GITHUB_TOKEN}`. The app tells the browser the
*name* and whether it resolved, never the value — and every response is run
through a redaction pass on the way out, so even a server that echoes its own
token in an error message shows up as `${GITHUB_TOKEN}` in the transcript.

If you edit `.env` while the app is running, press **Details → Check Google
Cloud** or just restart; the file is re-read on demand.

## 9. Where things land

Everything a tool writes goes to `app/data/workspace`, and the **Files** tab
lists it. That folder is also the only place filesystem-class servers are
allowed to touch — a spec that tries to point one at your home directory, or at
this repo, is refused before it starts.

Conversations live in `app/data/conversations` as plain JSON. Delete one from
the rail with the × on hover.

## Troubleshooting

**"DefaultCredentialsError"** — step 2. This is the common one.

**Claude says `RESOURCE_EXHAUSTED` / quota exceeded** — the project has no
quota for Anthropic base models, which is where every new project starts. The
message names the base model, e.g. `anthropic-claude-sonnet`. Open **Vertex AI →
Model Garden**, find the Claude model, press **Enable**, and if that alone is not
enough request quota for
`aiplatform.googleapis.com/global_online_prediction_requests_per_base_model`.
Nothing in this app can grant it. **Details → Check Google Cloud** tells you the
moment it is granted.

**Claude says the model `was not found`** — wrong region. Claude on Vertex is
served from `global`, which is the default here; only change
`CLAUDE_VERTEX_REGION` if you know your project is set up otherwise.

**Only one Gemini model in the dropdown** — the model listing needs a quota
project on your credentials. The app attaches one itself now, but if you see a
403 mentioning "quota project", run
`gcloud auth application-default set-quota-project your-project-id`.

**A server stuck on an error** — open its card and read the message; it carries
the last few lines the child process wrote to stderr. `restart` clears a wedged
one. A server that dies is restarted automatically on the next call.

**A server that needs a token** refuses by name: *"github needs GITHUB_TOKEN in
your .env file"*. Put it in `.env`, then reopen its tool list.

**A server shows as not running when you expected it to be** — that is the idle
reaper. Nothing starts until it is used, and anything unused for ten minutes is
stopped so it is not holding a child process for nothing. The next call brings it
back; you lose a second, not a session. `CHAT_IDLE_TIMEOUT` changes the window,
and at most `CHAT_MAX_RUNNING` (12) run at once — reaching that stops whatever
has been idle longest rather than refusing to start what you asked for.

**Empty report, no error** — almost always a filter on a value that does not
exist. Ask the model to run `inspect_tables` and check the real values before
the `WHERE` clause.

**Too slow / too much context** — turn servers off. Thirty tools is a lot of
description to send before every message.

## Where the pieces are

| | |
| --- | --- |
| `app/` | this app — server, MCP registry, model adapters, the page |
| `servers/` | the MCP servers this repo ships |
| `warehouse/` | SQL that builds the BigQuery star schema |
| `examples/` | Gemini driving three MCP servers to migrate Teradata SQL |

`app/README.md` covers why the MCP sessions are structured the way they are, and
what must not be "cleaned up" in the model adapters.
