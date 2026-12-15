# app

The chat app: a Vertex AI model, the MCP servers you turn on, and the loop
between them.

```bash
../servers/sql-report-mcp/.venv/bin/python server.py
```

## Layout

| File | |
| --- | --- |
| `server.py` | Starlette routes, NDJSON streaming, the Host allow-list |
| `worker.py` | One MCP session per server, owned by a task that never hands it over |
| `registry.py` | The catalogue plus your own servers: add, enable, restart, remove |
| `specs.py` | What a registration may be — the command and URL allow-lists live here |
| `catalog.py` | The seventeen built-in server definitions |
| `env.py` | `.env`, `${VAR}` expansion, and the redaction pass |
| `auth.py` | Refreshing ADC bearer for the Google-managed endpoints |
| `chat.py` | One turn: tool loop, events, conversation persistence |
| `elicitation.py` | Server-asks-user, and destructive-call confirmation |
| `models/` | `base` (the adapter contract), `gemini`, `claude` |
| `static/` | The page. Plain HTML, CSS and JS — no build step |

## Three decisions worth knowing

**`ClientSessionGroup` is not used.** It looks like exactly the right thing —
it aggregates tools across servers and keeps a reverse index — but
`_establish_session` pushes every per-session `AsyncExitStack` onto the group's
own stack, and `disconnect_from_server` closes it directly. Both then have to
run in whatever task entered the group. An HTTP handler is a different task by
construction, so `POST /api/servers/{id}/restart` could never close cleanly.
`worker.py` gives each server a task that opens the session, serves calls off a
queue, and closes it — the queue is the only thing another task touches.

**The browser transport is NDJSON plus a POST, not a WebSocket.** Assistant
output is one-way, and the existing streaming helper already survives
long-running BigQuery and Chromium calls. The one genuine round trip is
elicitation: the question goes out on the stream, a future is parked, and an
ordinary `POST /api/elicit` resolves it while `call_tool` is still awaiting. A
WebSocket would add a dependency and *lose* a guard — WS handshakes are not
subject to CORS, so the Host check would need hand-rolled `Origin` handling.

**Tool names are namespaced `server__tool`.** With a dozen servers enabled,
collisions are certain — `list_charts` and `list_reports` are one letter apart
already. `__` is the separator because Gemini allows `[a-zA-Z0-9_.-]` and
Anthropic allows only `[a-zA-Z0-9_-]`; a dot would break the second.
`examples/migration-assistant` raises on a collision instead, which is fine for
three fixed servers and not for a catalogue.

## Adapters

`models/base.py` defines `configure` / `load` / `step` / `record`. The
transcript is provider-neutral and lives in `chat.Conversation`, not inside a
model client — that is what makes switching model mid-conversation work, and
what lets a conversation survive a restart.

Two details in `models/gemini.py` are load-bearing and must not be tidied away:
`parameters_json_schema=` rather than `parameters=` (the OpenAPI-subset field
rejects the `$defs`/`$ref` shapes MCP servers emit), and
`automatic_function_calling(disable=True)` (the SDK deep-copies its config, and
a live MCP session holds asyncio objects that cannot be pickled).

`models/claude.py` sends **no** `temperature`, `top_p` or `top_k` — the current
Claude models reject them outright — and puts every `tool_result` in one user
message, because splitting them suppresses parallel tool use on the next turn.

## Events on the wire

```jsonc
{"type":"start",   "provider":"gemini","model":"…","tools":31,"servers":["mermaid","bigquery"]}
{"type":"delta",   "text":"Bölge bazında"}
{"type":"call",    "id":"…","server":"mermaid","tool":"render_chart","arguments":{…}}
{"type":"confirm", "id":"…","server":"bigquery","tool":"run_warehouse_script","reason":"…"}
{"type":"elicit",  "id":"…","server":"mermaid","mode":"form","message":"…","schema":{…}}
{"type":"result",  "id":"…","text":"…","error":false,"images":[…],"files":["chart.png"],"ms":812}
{"type":"log",     "server":"…","level":"warning","text":"…"}
{"type":"answer",  "text":"…","turns":4,"seconds":22.7}
{"type":"fatal",   "message":"…","hint":"run `gcloud auth application-default login` …"}
```

Every one of them passes through `env.redact_event()` on the way out.
