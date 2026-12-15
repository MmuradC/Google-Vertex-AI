"use strict";

/* ------------------------------------------------------------------ utils */

const $ = (id) => document.getElementById(id);
const el = (tag, className, text) => {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
};
const escapeHtml = (value) =>
  String(value ?? "").replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

let toastTimer;
function toast(message) {
  const node = $("toast");
  node.textContent = message;
  node.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (node.hidden = true), 2800);
}

async function api(path, options) {
  const response = await fetch(path, options);
  const text = await response.text();
  let body;
  try { body = text ? JSON.parse(text) : {}; }
  catch { throw new Error(text.slice(0, 300) || `HTTP ${response.status}`); }
  if (!response.ok) throw new Error(body.error || `HTTP ${response.status}`);
  return body;
}
const post = (path, payload) =>
  fetch(path, { method: "POST", headers: { "Content-Type": "application/json" },
                body: JSON.stringify(payload) });
const postJson = (path, payload) =>
  api(path, { method: "POST", headers: { "Content-Type": "application/json" },
              body: JSON.stringify(payload) });

/** Read a newline-delimited JSON stream as it arrives. */
async function* ndjson(response) {
  if (!response.ok && (response.headers.get("content-type") || "").includes("json")) {
    const body = await response.json().catch(() => ({}));
    yield { type: "fatal", message: body.error || `HTTP ${response.status}` };
    return;
  }
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let index;
    while ((index = buffer.indexOf("\n")) >= 0) {
      const line = buffer.slice(0, index).trim();
      buffer = buffer.slice(index + 1);
      if (line) yield JSON.parse(line);
    }
  }
  if (buffer.trim()) yield JSON.parse(buffer.trim());
}

/** A pipe table: header row, a dashes row, then body rows. */
function table(block) {
  const rows = block.split("\n").filter((line) => line.trim().startsWith("|"));
  const cells = (line) => line.trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim());
  const head = cells(rows[0]);
  const body = rows.slice(2).map(cells);
  const th = head.map((c) => `<th>${c}</th>`).join("");
  const tb = body.map((r) => `<tr>${r.map((c) => `<td>${c}</td>`).join("")}</tr>`).join("");
  return `<table><thead><tr>${th}</tr></thead><tbody>${tb}</tbody></table>`;
}

/** Just enough markdown for what these models write. */
function md(text) {
  const fences = [];
  let out = escapeHtml(text).replace(/```(\w*)\n([\s\S]*?)```/g, (_, lang, code) => {
    fences.push(`<pre><code class="lang-${escapeHtml(lang)}">${code}</code></pre>`);
    return `@@FENCE${fences.length - 1}@@`;
  });
  out = out.split(/\n{2,}/).map((block) => {
    const trimmed = block.trim();
    if (!trimmed) return "";
    if (/^@@FENCE\d+@@$/.test(trimmed)) return trimmed;
    const inline = trimmed
      .replace(/^### (.*)$/gm, "<h3>$1</h3>")
      .replace(/^## (.*)$/gm, "<h2>$1</h2>")
      .replace(/^# (.*)$/gm, "<h1>$1</h1>")
      .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
      .replace(/`([^`\n]+)`/g, "<code>$1</code>");
    if (/^\|.*\|\s*$/m.test(inline) && /^\|[\s:|-]+\|\s*$/m.test(inline)) return table(inline);
    if (/^\s*[-*] /m.test(inline)) {
      return "<ul>" + inline.split("\n")
        .map((l) => l.replace(/^\s*[-*] (.*)$/, "<li>$1</li>")).join("") + "</ul>";
    }
    if (/^<h[123]>/.test(inline)) return inline;
    return `<p>${inline.replace(/\n/g, "<br>")}</p>`;
  }).join("\n");
  return out.replace(/@@FENCE(\d+)@@/g, (_, i) => fences[Number(i)] ?? "");
}

/* --------------------------------------------------- code blocks, diagrams */

/* Every fenced block gets a toolbar in its top-left corner; a ```mermaid block
   also gets drawn. The drawing happens in the page rather than through the
   mermaid MCP server, because this is display and not a tool call: it should
   work whether or not that server is switched on, and an SVG stays selectable
   and sharp where a returned PNG would not. */

let mermaidLoading = null;

const prefersDark = () => window.matchMedia("(prefers-color-scheme: dark)").matches;

function loadMermaid() {
  if (mermaidLoading) return mermaidLoading;
  mermaidLoading = new Promise((resolve, reject) => {
    const script = document.createElement("script");
    script.src = "/vendor/mermaid.min.js";
    script.onload = () => {
      try {
        window.mermaid.initialize({
          startOnLoad: false,
          theme: prefersDark() ? "dark" : "default",
          securityLevel: "strict",
          fontFamily: getComputedStyle(document.body).fontFamily,
        });
        resolve(window.mermaid);
      } catch (err) { reject(err); }
    };
    script.onerror = () =>
      reject(new Error("mermaid.js is not available — run npm install in servers/mermaid-mcp"));
    document.head.append(script);
  });
  return mermaidLoading;
}

/** Copy text, falling back to a hidden selection where the async API is denied.
 *
 * `navigator.clipboard` needs a secure context and, in some browsers, a gesture
 * it is willing to count. localhost qualifies as secure, but the older
 * selection-based path costs six lines and removes the question.
 */
async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    const area = document.createElement("textarea");
    area.value = text;
    area.setAttribute("readonly", "");
    area.style.cssText = "position:fixed;top:-1000px;opacity:0";
    document.body.append(area);
    area.select();
    let ok = false;
    try { ok = document.execCommand("copy"); } catch { ok = false; }
    area.remove();
    return ok;
  }
}

function codeBar(getCode, extra) {
  const bar = el("div", "code-bar");
  const copy = el("button", "code-btn", "Kopyala");
  copy.addEventListener("click", async () => {
    if (await copyText(getCode())) {
      copy.textContent = "Kopyalandı";
      copy.classList.add("is-done");
      setTimeout(() => {
        copy.textContent = "Kopyala";
        copy.classList.remove("is-done");
      }, 1400);
    } else {
      toast("could not reach the clipboard — select the code and copy it");
    }
  });
  bar.append(copy);
  if (extra) bar.append(extra);
  return bar;
}

let diagramSeq = 0;

/** Add toolbars and draw mermaid blocks. Safe to call twice on the same root. */
async function enhanceCode(root) {
  if (!root) return;

  for (const pre of root.querySelectorAll("pre:not([data-enhanced])")) {
    const code = pre.querySelector("code");
    if (!code) continue;
    pre.dataset.enhanced = "1";
    if (code.classList.contains("lang-mermaid")) continue; // drawn below instead
    const wrap = el("div", "code-wrap");
    pre.parentNode.insertBefore(wrap, pre);
    wrap.append(codeBar(() => code.textContent), pre);
  }

  const blocks = [...root.querySelectorAll("pre > code.lang-mermaid")]
    .filter((code) => !code.dataset.drawn);
  if (!blocks.length) return;

  let mermaid = null;
  let loadError = "";
  try { mermaid = await loadMermaid(); }
  catch (err) { loadError = err.message; }

  for (const code of blocks) {
    code.dataset.drawn = "1";
    const source = code.textContent;
    const pre = code.parentElement;

    const block = el("div", "mermaid-block");
    const view = el("div", "mermaid-view");
    const toggle = el("button", "code-btn", "Kod");
    let showingSource = false;
    toggle.addEventListener("click", () => {
      showingSource = !showingSource;
      view.hidden = showingSource;
      pre.hidden = !showingSource;
      toggle.textContent = showingSource ? "Diyagram" : "Kod";
    });

    pre.parentNode.insertBefore(block, pre);
    block.append(codeBar(() => source, toggle), view, pre);
    pre.hidden = true;

    const fallToSource = (message) => {
      view.innerHTML = "";
      view.append(el("div", "mermaid-error", message));
      pre.hidden = false;
    };

    if (!mermaid) {
      fallToSource(loadError);
      continue;
    }
    try {
      const { svg } = await mermaid.render(`d${++diagramSeq}`, source);
      view.innerHTML = svg;
    } catch (err) {
      // Broken or half-written diagram: say so and show the source rather than
      // leaving an empty frame.
      fallToSource("This diagram did not parse: " +
        String(err && err.message ? err.message : err).split("\n")[0]);
    }
  }
}

/* ------------------------------------------------------------------ state */

let settings = {};
let servers = [];
let conversationId = null;
let running = false;
let thread = null;

/* ------------------------------------------------------------------ boot */

const EXAMPLES = [
  "Hangi tablolar var, hepsini listele",
  "5G oturum kurulum akışını mermaid ile çiz",
  "average latency by region over the last 30 days, as an Excel report",
  "warehouse'daki 2 numaralı sorguyu çalıştır",
];

async function boot() {
  settings = await api("/api/config");
  $("brand-project").textContent = settings.project;
  $("env-path").textContent = settings.env_file;

  const box = $("examples");
  for (const text of EXAMPLES) {
    const chip = el("button", "chip", text);
    chip.addEventListener("click", () => { $("prompt").value = text; $("prompt").focus(); autosize(); });
    box.append(chip);
  }

  const category = $("custom-category");
  for (const [id, label] of Object.entries(settings.categories || {})) {
    category.append(new Option(label, id));
  }
  category.value = "custom";
  const command = $("custom-command");
  for (const name of settings.commands || []) command.append(new Option(name, name));

  await Promise.all([loadModels(), loadServers(), loadStatus(false), loadConversations()]);
}

/* ----------------------------------------------------------------- models */

async function loadModels(force) {
  const provider = $("provider"), model = $("model");
  try {
    const data = await api("/api/models" + (force ? "?refresh=1" : ""));
    provider.textContent = "";
    window._providers = data.providers;
    for (const p of data.providers) provider.append(new Option(p.label, p.id));
    provider.value = data.providers[0].id;
    fillModels();
    const failed = data.providers.filter((p) => p.error);
    if (failed.length) toast(failed[0].error.slice(0, 90));
  } catch (err) {
    toast(err.message);
  }
}

function fillModels() {
  const provider = (window._providers || []).find((p) => p.id === $("provider").value);
  const model = $("model");
  model.textContent = "";
  if (!provider) return;
  for (const m of provider.models) {
    const bits = [];
    if (m.input_tokens) bits.push(`${Math.round(m.input_tokens / 1000)}k`);
    if (m.needs_enable) bits.push("Model Garden");
    model.append(new Option(bits.length ? `${m.label} · ${bits.join(" · ")}` : m.label, m.id));
  }
  if (provider.default) model.value = provider.default;
}

$("provider").addEventListener("change", fillModels);
$("refresh-models").addEventListener("click", () => loadModels(true));

/* ------------------------------------------------------------------ setup */

async function loadStatus(deep) {
  try {
    const data = await api(`/api/status${deep ? "?deep=1" : ""}`);
    const mini = $("checks-mini");
    mini.textContent = "";
    for (const item of data.items.slice(0, 4)) {
      const row = el("div", "mini");
      row.append(el("span", `dot ${item.state}`), el("span", null, item.label));
      mini.append(row);
    }
    const full = $("checks-full");
    full.textContent = "";
    for (const item of data.items) {
      const card = el("div", `check ${item.state}`);
      card.append(el("div", "check-label", item.label));
      card.append(el("div", "check-detail", item.detail));
      if (item.fix && item.state !== "ok") {
        const cmd = el("pre", "cmd");
        cmd.append(el("code", null, item.cwd ? `cd ${item.cwd} && ${item.fix}` : item.fix),
                   el("button", "copy", "copy"));
        card.append(cmd);
      }
      full.append(card);
    }
  } catch (err) { toast(err.message); }
}

/* ------------------------------------------------------------------ guide */

let guideLoaded = false;
$("open-guide").addEventListener("click", async () => {
  $("guide-dialog").showModal();
  if (guideLoaded) return;
  const body = $("guide-body");
  body.innerHTML = `<div class="empty">loading…</div>`;
  try {
    const data = await api("/api/tutorial");
    body.innerHTML = md(data.markdown);
    enhanceCode(body);
    guideLoaded = true;
  } catch (err) {
    body.innerHTML = `<div class="notice">${escapeHtml(err.message)}</div>`;
  }
});
$("close-guide").addEventListener("click", () => $("guide-dialog").close());

$("open-setup").addEventListener("click", () => $("setup-dialog").showModal());
$("close-setup").addEventListener("click", () => $("setup-dialog").close());
$("deep-check").addEventListener("click", async (e) => {
  e.target.disabled = true; e.target.textContent = "checking…";
  await loadStatus(true);
  e.target.disabled = false; e.target.textContent = "Check Google Cloud";
});
document.addEventListener("click", (event) => {
  const copy = event.target.closest(".copy");
  if (copy) {
    navigator.clipboard.writeText(copy.parentElement.querySelector("code").textContent)
      .then(() => toast("copied")).catch(() => toast("could not copy"));
  }
});

/* ---------------------------------------------------------------- servers */

async function loadServers() {
  try {
    const data = await api("/api/servers");
    servers = data.servers;
    renderServers();
    updateToolCount();
  } catch (err) { toast(err.message); }
}

function updateToolCount() {
  const on = servers.filter((s) => s.enabled);
  const tools = on.reduce((n, s) => n + (s.state.tools || 0), 0);
  $("tool-count").textContent = `${on.length} servers · ${tools || "?"} tools`;
}

function renderServers() {
  const box = $("server-list");
  box.textContent = "";
  const groups = {};
  for (const s of servers) (groups[s.category_label] ||= []).push(s);

  $("panel-note").textContent =
    `${servers.filter((s) => s.enabled).length} of ${servers.length} enabled. ` +
    `Turn one on and its tools reach the model on your next message.`;

  for (const [label, list] of Object.entries(groups)) {
    box.append(el("div", "cat", label));
    for (const s of list) box.append(serverCard(s));
  }
}

function serverCard(s) {
  const card = el("div", "srv" + (s.enabled ? " on" : ""));
  const top = el("div", "srv-top");

  const sw = el("label", "switch");
  const input = el("input");
  input.type = "checkbox";
  input.checked = s.enabled;
  input.addEventListener("change", async () => {
    input.disabled = true;
    try {
      await postJson(`/api/servers/${s.id}/enable`, { enabled: input.checked });
      await loadServers();
    } catch (err) { toast(err.message); input.checked = !input.checked; }
    input.disabled = false;
  });
  sw.append(input, el("span", "slider"));

  top.append(sw, el("span", "srv-name", s.label || s.id));
  card.append(top);
  if (s.description) card.append(el("div", "srv-desc", s.description));

  const meta = el("div", "srv-meta");
  meta.append(el("span", "tag", s.transport.kind));
  if (s.state.running) meta.append(el("span", "tag ok", `${s.state.tools} tools`));
  for (const secret of s.secrets) {
    // An optional credential that is absent is not a fault — the Kaggle server
    // searches without one and only needs it to download.
    const state = secret.resolved ? "ok" : (secret.optional ? "" : "bad");
    const label = secret.resolved ? "✓" : (secret.optional ? "optional" : "missing");
    meta.append(el("span", `tag ${state}`.trim(), `${secret.name} ${label}`));
  }

  if (s.enabled) {
    const tools = el("button", "btn btn-small", "tools");
    tools.addEventListener("click", () => showTools(s));
    meta.append(tools);
    const restart = el("button", "btn btn-small", "restart");
    restart.addEventListener("click", async () => {
      restart.disabled = true;
      try { await postJson(`/api/servers/${s.id}/restart`, {}); toast(`${s.id} restarted`); await loadServers(); }
      catch (err) { toast(err.message); }
      restart.disabled = false;
    });
    meta.append(restart);
  }
  if (s.source === "user") {
    const del = el("button", "btn btn-small", "delete");
    del.addEventListener("click", async () => {
      if (!confirm(`Remove ${s.id}?`)) return;
      try { await api(`/api/servers/${s.id}`, { method: "DELETE" }); await loadServers(); }
      catch (err) { toast(err.message); }
    });
    meta.append(del);
  }
  card.append(meta);

  if (s.notes) card.append(el("div", "srv-desc", s.notes));
  if (s.state.error) card.append(el("div", "srv-err", s.state.error.slice(0, 300)));
  return card;
}

async function showTools(s) {
  $("tools-title").textContent = `${s.label || s.id} — tools`;
  const body = $("tools-body");
  body.innerHTML = `<div class="empty">loading…</div>`;
  $("tools-dialog").showModal();
  try {
    const data = await api(`/api/servers/${s.id}/tools`);
    body.textContent = "";
    if (!data.tools.length) body.innerHTML = `<div class="empty">no tools</div>`;
    for (const t of data.tools) {
      const row = el("div", "tool-row");
      const name = el("div", "tool-row-name", t.name);
      if (t.destructive) name.append(el("span", "tag bad", " destructive"));
      else if (t.read_only) name.append(el("span", "tag ok", " read-only"));
      row.append(name, el("div", "tool-row-desc", t.description));
      body.append(row);
    }
  } catch (err) {
    body.innerHTML = `<div class="notice">${escapeHtml(err.message)}</div>`;
  }
}
$("close-tools").addEventListener("click", () => $("tools-dialog").close());

/* ------------------------------------------------------------ custom form */

$("custom-kind").addEventListener("change", () => {
  const stdio = $("custom-kind").value === "stdio";
  $("stdio-fields").hidden = !stdio;
  $("url-fields").hidden = stdio;
});

function parseLines(text, separator) {
  const out = {};
  for (const line of (text || "").split("\n")) {
    const trimmed = line.trim();
    if (!trimmed) continue;
    const at = trimmed.indexOf(separator);
    if (at < 0) continue;
    out[trimmed.slice(0, at).trim()] = trimmed.slice(at + 1).trim();
  }
  return out;
}

$("custom-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = new FormData(event.target);
  const kind = form.get("kind");
  const spec = {
    id: (form.get("id") || "").trim(),
    label: (form.get("label") || "").trim(),
    category: form.get("category"),
    enabled: true,
    policy: { confirm: form.get("confirm") },
    transport: { kind },
  };
  if (kind === "stdio") {
    spec.transport.command = form.get("command");
    spec.transport.args = (form.get("args") || "").split("\n").map((s) => s.trim()).filter(Boolean);
    spec.transport.env = parseLines(form.get("env"), "=");
  } else {
    spec.transport.url = (form.get("url") || "").trim();
    spec.transport.auth = form.get("auth");
    spec.transport.bearer = (form.get("bearer") || "").trim();
    spec.transport.headers = parseLines(form.get("headers"), ":");
  }

  const error = $("custom-error");
  error.hidden = true;
  try {
    await postJson("/api/servers", spec);
    event.target.reset();
    $("custom-kind").dispatchEvent(new Event("change"));
    toast(`${spec.id} added`);
    document.querySelector('.tab[data-tab="catalog"]').click();
    await loadServers();
  } catch (err) {
    error.textContent = err.message;
    error.hidden = false;
  }
});

document.querySelectorAll(".tab").forEach((tab) =>
  tab.addEventListener("click", () => {
    document.querySelectorAll(".tab").forEach((t) => t.classList.remove("is-active"));
    document.querySelectorAll(".tab-body").forEach((b) => b.classList.remove("is-active"));
    tab.classList.add("is-active");
    $(`tab-${tab.dataset.tab}`).classList.add("is-active");
    if (tab.dataset.tab === "files") loadFiles();
  }));

/* ------------------------------------------------- resizing and collapsing */

/* Both side panels drag from the strip between them and the chat, collapse
   from their ☰, and remember both across reloads. Widths are written to a
   custom property rather than to the element so the collapsed state can hide
   the panel without losing the width it had. */

const LAYOUT = {
  rail:  { el: "rail",  varName: "--rail-w",  min: "--rail-min",  max: "--rail-max",
           side: "left",  def: 220, key: "railWidth", openKey: "railOpen",
           handle: "resize-rail",  toggle: "toggle-rail" },
  panel: { el: "panel", varName: "--panel-w", min: "--panel-min", max: "--panel-max",
           side: "right", def: 340, key: "panelWidth", openKey: "panelOpen",
           handle: "resize-panel", toggle: "toggle-panel" },
};

const store = {
  get(key, fallback) {
    try { const v = localStorage.getItem("chat." + key); return v === null ? fallback : v; }
    catch { return fallback; }
  },
  set(key, value) { try { localStorage.setItem("chat." + key, value); } catch { /* private mode */ } },
};

const limit = (name) =>
  parseInt(getComputedStyle(document.documentElement).getPropertyValue(name), 10);

function setWidth(spec, px) {
  const width = Math.round(Math.min(Math.max(px, limit(spec.min)), limit(spec.max)));
  document.documentElement.style.setProperty(spec.varName, width + "px");
  store.set(spec.key, width);
  return width;
}

function setOpen(spec, open) {
  $(spec.el).classList.toggle("is-hidden", !open);
  $(spec.handle).classList.toggle("is-hidden", !open);
  $(spec.toggle).setAttribute("aria-expanded", String(open));
  store.set(spec.openKey, open ? "1" : "0");
}

// Under 1000px the panels overlay the chat rather than squeezing it, so an
// untouched install starts with both out of the way.
const NARROW = window.matchMedia("(max-width: 1000px)").matches;

function setupPane(spec) {
  const saved = parseInt(store.get(spec.key, ""), 10);
  if (Number.isFinite(saved)) setWidth(spec, saved);

  // Read before setOpen writes, or the stored value is always "found".
  const remembered = store.get(spec.openKey, null);
  setOpen(spec, remembered === null ? !NARROW : remembered === "1");

  $(spec.toggle).addEventListener("click", () =>
    setOpen(spec, $(spec.el).classList.contains("is-hidden")));

  const handle = $(spec.handle);
  handle.addEventListener("pointerdown", (event) => {
    if (event.button !== 0) return;
    event.preventDefault();
    handle.classList.add("is-dragging");
    document.body.classList.add("is-resizing");

    // The listeners go on the window, not the handle: a drag leaves a 6px strip
    // immediately, and pointer capture alone would drop the move events the
    // moment anything interrupts it.
    const move = (e) => {
      const box = document.querySelector(".app").getBoundingClientRect();
      setWidth(spec, spec.side === "left" ? e.clientX - box.left : box.right - e.clientX);
    };
    const up = () => {
      handle.classList.remove("is-dragging");
      document.body.classList.remove("is-resizing");
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", up);
      window.removeEventListener("pointercancel", up);
    };
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", up);
    window.addEventListener("pointercancel", up);
  });

  // Double-click the strip to go back to the width it shipped with.
  handle.addEventListener("dblclick", () => setWidth(spec, spec.def));

  // Keyboard: the strip is focusable, arrows nudge, Enter collapses.
  handle.tabIndex = 0;
  handle.setAttribute("role", "separator");
  handle.setAttribute("aria-orientation", "vertical");
  handle.addEventListener("keydown", (event) => {
    const step = event.shiftKey ? 40 : 10;
    const current = $(spec.el).getBoundingClientRect().width;
    if (event.key === "ArrowLeft") setWidth(spec, current + (spec.side === "left" ? -step : step));
    else if (event.key === "ArrowRight") setWidth(spec, current + (spec.side === "left" ? step : -step));
    else if (event.key === "Enter" || event.key === " ") setOpen(spec, false);
    else return;
    event.preventDefault();
  });
}

setupPane(LAYOUT.rail);
setupPane(LAYOUT.panel);

/* ------------------------------------------------------------------ files */

async function loadFiles() {
  const box = $("file-list");
  box.innerHTML = `<div class="empty">loading…</div>`;
  try {
    const data = await api("/api/files");
    box.textContent = "";
    if (!data.files.length) {
      box.innerHTML = `<div class="empty">Nothing yet. Files tools write land in<br><code>${escapeHtml(data.workspace)}</code></div>`;
      return;
    }
    for (const f of data.files) {
      const row = el("div", "tool-row");
      const link = el("a", "tool-row-name", f.name);
      link.href = `/api/files/${encodeURI(f.name)}`;
      link.target = "_blank";
      link.rel = "noopener";
      row.append(link, el("div", "tool-row-desc", `${f.kb} KB`));
      box.append(row);
    }
  } catch (err) { box.innerHTML = `<div class="notice">${escapeHtml(err.message)}</div>`; }
}

/* ---------------------------------------------------------- conversations */

async function loadConversations() {
  try {
    const data = await api("/api/conversations");
    const box = $("conversations");
    box.textContent = "";
    for (const c of data.conversations) {
      const row = el("div", "conv" + (c.id === conversationId ? " is-active" : ""));
      row.append(el("span", "conv-title", c.title || c.id));
      const del = el("button", "conv-del", "×");
      del.addEventListener("click", async (e) => {
        e.stopPropagation();
        await api(`/api/conversations/${c.id}`, { method: "DELETE" });
        if (c.id === conversationId) newChat();
        loadConversations();
      });
      row.append(del);
      row.addEventListener("click", () => openConversation(c.id));
      box.append(row);
    }
  } catch { /* the rail is not worth a toast */ }
}

function ensureThread() {
  if (thread) return thread;
  $("messages").textContent = "";
  thread = el("div", "thread");
  $("messages").append(thread);
  return thread;
}

function newChat() {
  conversationId = null;
  thread = null;
  $("messages").innerHTML = "";
  const welcome = el("div", "welcome");
  welcome.innerHTML = `<h1>Ask, and it will use your tools</h1>
    <p>Models come from Vertex AI. The tools come from the MCP servers you turn on
       in the panel on the right.</p>`;
  const chips = el("div", "examples");
  for (const text of EXAMPLES) {
    const chip = el("button", "chip", text);
    chip.addEventListener("click", () => { $("prompt").value = text; $("prompt").focus(); autosize(); });
    chips.append(chip);
  }
  welcome.append(chips);
  $("messages").append(welcome);
  loadConversations();
}
$("new-chat").addEventListener("click", newChat);

async function openConversation(cid) {
  try {
    const data = await api(`/api/conversations/${cid}`);
    conversationId = cid;
    thread = null;
    ensureThread();
    for (const turn of data.turns) {
      if (turn.role === "user") addUser(turn.text);
      else if (turn.role === "assistant") {
        if (turn.text) enhanceCode(addAssistant(turn.text));
        for (const call of turn.calls || []) {
          const card = addToolCard(call);
          card.settle({ text: "(from an earlier session)", error: false });
        }
      } else if (turn.role === "tool") {
        for (const result of turn.results || []) {
          const card = [...thread.querySelectorAll(".tool")].reverse()
            .find((n) => n.dataset.callId === result.call_id);
          if (card && card._settle) card._settle({ text: result.text, error: result.is_error });
        }
      }
    }
    loadConversations();
    scrollDown();
  } catch (err) { toast(err.message); }
}

/* ------------------------------------------------------------------- chat */

function scrollDown() {
  const box = $("messages");
  box.scrollTop = box.scrollHeight;
}

function addUser(text) {
  const wrap = el("div", "msg msg-user");
  wrap.append(el("div", "bubble", text));
  ensureThread().append(wrap);
  return wrap;
}

function addAssistant(text) {
  const wrap = el("div", "msg msg-assistant");
  const body = el("div", "body");
  body.innerHTML = md(text || "");
  wrap.append(body);
  ensureThread().append(wrap);
  return body;
}

function addToolCard(call) {
  const card = el("div", "tool");
  card.dataset.callId = call.id || "";
  const head = el("div", "tool-head");
  head.append(el("span", "tool-server", call.server || "?"));
  head.append(el("span", "tool-name", call.tool || call.name || ""));
  head.append(el("span", "tool-args", JSON.stringify(call.arguments || {})));
  const state = el("span", "tool-ms");
  state.append(el("span", "spin"));
  head.append(state);
  card.append(head);

  const body = el("div", "tool-body");
  body.append(el("pre", "args", JSON.stringify(call.arguments || {}, null, 2)));
  const output = el("pre", null, "running…");
  body.append(output);
  card.append(body);
  head.addEventListener("click", () => card.classList.toggle("is-open"));
  ensureThread().append(card);

  /* Anything a tool *produced* goes below the card, outside the collapsible
     body: an image or a file is the result, and burying it behind a click meant
     a rendered chart looked like nothing had happened. The raw text and the
     arguments stay collapsed, because those are for when you want to debug. */
  const shown = el("div", "tool-output");
  card.append(shown);

  card._settle = (event) => {
    state.textContent = event.ms ? `${event.ms} ms` : (event.error ? "failed" : "done");
    output.textContent = event.text || "(no output)";
    if (event.error) card.classList.add("is-error", "is-open");
    if (event.declined) card.classList.add("is-declined");

    for (const image of event.images || []) {
      const img = el("img", "tool-image");
      img.src = `data:${image.mime};base64,${image.data}`;
      img.title = "Click to open full size";
      img.addEventListener("click", () => window.open(img.src, "_blank"));
      shown.append(img);
    }
    if ((event.files || []).length) {
      const links = el("div", "file-links");
      for (const name of event.files) {
        const a = el("a", "file-link", name);
        a.href = `/api/files/${encodeURIComponent(name)}`;
        a.target = "_blank"; a.rel = "noopener";
        links.append(a);
      }
      shown.append(links);
    }
    // A tool that answers with a ```mermaid block gets drawn like any other, so
    // the diagram appears whether the model wrote it or a server returned it.
    if (!event.error && /```mermaid/.test(event.text || "")) {
      const rendered = el("div", "body");
      rendered.innerHTML = md(event.text);
      shown.append(rendered);
      enhanceCode(rendered);
    }
  };
  card.settle = card._settle;
  return card;
}

function addAsk(event) {
  const card = el("div", "ask" + (event.type === "confirm" ? " confirm" : ""));
  card.append(el("div", "ask-title",
    event.type === "confirm" ? `Allow ${event.server} → ${event.tool}?` : `${event.server} is asking`));
  card.append(el("div", "ask-msg",
    event.type === "confirm" ? `${event.reason}.\n${JSON.stringify(event.arguments, null, 2)}` : event.message));

  const inputs = {};
  if (event.type === "elicit" && event.mode === "url") {
    const link = el("a", null, event.url);
    link.href = event.url; link.target = "_blank"; link.rel = "noopener noreferrer";
    card.append(link);
  } else if (event.type === "elicit") {
    const props = (event.schema && event.schema.properties) || {};
    for (const [name, field] of Object.entries(props)) {
      const wrap = el("div", "ask-field");
      wrap.append(el("div", "check-label", field.title || name));
      if (field.enum) {
        const names = field.enumNames || field.enum;
        field.enum.forEach((value, i) => {
          const option = el("label", "ask-opt");
          const radio = el("input");
          radio.type = "radio"; radio.name = name; radio.value = value;
          if (i === 0) radio.checked = true;
          option.append(radio, el("span", null, names[i] || value));
          wrap.append(option);
        });
        inputs[name] = () => (card.querySelector(`input[name="${name}"]:checked`) || {}).value;
      } else if (field.type === "boolean") {
        const box = el("input"); box.type = "checkbox";
        wrap.append(box);
        inputs[name] = () => box.checked;
      } else {
        const input = el("input");
        input.type = field.type === "number" || field.type === "integer" ? "number" : "text";
        if (field.description) input.placeholder = field.description;
        wrap.append(input);
        inputs[name] = () => (field.type === "number" || field.type === "integer"
          ? Number(input.value) : input.value);
      }
      card.append(wrap);
    }
  }

  const actions = el("div", "ask-actions");
  const answer = async (action) => {
    const content = {};
    if (action === "accept") for (const [name, read] of Object.entries(inputs)) content[name] = read();
    card.classList.add("answered");
    actions.querySelectorAll("button").forEach((b) => (b.disabled = true));
    try { await postJson("/api/elicit", { id: event.id, action, content }); }
    catch (err) { toast(err.message); }
  };
  const accept = el("button", "btn btn-primary btn-small",
    event.type === "confirm" ? "Allow" : "Accept");
  accept.addEventListener("click", () => answer("accept"));
  const decline = el("button", "btn btn-small", event.type === "confirm" ? "Deny" : "Decline");
  decline.addEventListener("click", () => answer("decline"));
  actions.append(accept, decline);
  if (event.type === "elicit") {
    const cancel = el("button", "btn btn-small", "Cancel");
    cancel.addEventListener("click", () => answer("cancel"));
    actions.append(cancel);
  }
  card.append(actions);
  ensureThread().append(card);
  scrollDown();
}

function autosize() {
  const box = $("prompt");
  box.style.height = "auto";
  box.style.height = Math.min(box.scrollHeight, 200) + "px";
}
$("prompt").addEventListener("input", autosize);
$("prompt").addEventListener("keydown", (e) => {
  if ((e.metaKey || e.ctrlKey) && e.key === "Enter") send();
});
$("send").addEventListener("click", send);
$("stop").addEventListener("click", async () => {
  if (conversationId) await post(`/api/chat/${conversationId}/stop`, {}).catch(() => {});
});

async function send() {
  if (running) return;
  const prompt = $("prompt").value.trim();
  if (!prompt) return;

  running = true;
  $("send").disabled = true;
  $("stop").hidden = false;
  $("prompt").value = "";
  autosize();

  const welcome = $("welcome");
  if (welcome) welcome.remove();
  addUser(prompt);
  scrollDown();

  let live = null;
  const cards = {};

  /* Finish whatever the assistant was writing before something else takes over
     the thread. Without this, a ```mermaid block written *before* a tool call
     was thrown away unenhanced — no diagram, no copy button — and only the very
     last block in a turn ever got drawn. */
  const closeLive = () => {
    if (live) {
      live.classList.remove("cursor");
      enhanceCode(live);
    }
    live = null;
  };

  try {
    const response = await post("/api/chat", {
      prompt,
      conversation: conversationId,
      provider: $("provider").value,
      model: $("model").value,
    });

    for await (const event of ndjson(response)) {
      if (event.type === "start") {
        conversationId = event.conversation;
        $("tool-count").textContent = `${event.servers.length} servers · ${event.tools} tools`;
      } else if (event.type === "delta") {
        if (!live) { live = addAssistant(""); live.classList.add("cursor"); live._raw = ""; }
        live._raw += event.text;
        live.innerHTML = md(live._raw);
        live.classList.add("cursor");
        scrollDown();
      } else if (event.type === "call") {
        closeLive();
        cards[event.id] = addToolCard(event);
        scrollDown();
      } else if (event.type === "result") {
        const card = cards[event.id];
        if (card) card.settle(event);
        scrollDown();
      } else if (event.type === "elicit" || event.type === "confirm") {
        closeLive();
        addAsk(event);
      } else if (event.type === "log") {
        const line = el("div", `log-line ${event.level || ""}`,
          `${event.server || ""}: ${event.text}`);
        ensureThread().append(line);
      } else if (event.type === "answer") {
        if (live) { live.innerHTML = md(event.text); }
        else if (event.text) live = addAssistant(event.text);
        // Drawing happens here and in closeLive(), never per delta: md() re-runs
        // on every token and a half-written diagram would flicker and fail.
        closeLive();
        scrollDown();
      } else if (event.type === "fatal") {
        closeLive();
        const notice = el("div", "notice");
        notice.append(el("span", null, event.message));
        if (event.hint) notice.append(el("span", "hint", event.hint));
        ensureThread().append(notice);
        scrollDown();
      }
    }
  } catch (err) {
    const notice = el("div", "notice", err.message);
    ensureThread().append(notice);
  } finally {
    if (live) live.classList.remove("cursor");
    running = false;
    $("send").disabled = false;
    $("stop").hidden = true;
    loadConversations();
    loadServers();
  }
}

boot();
