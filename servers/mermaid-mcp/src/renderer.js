import path from "node:path";
import fs from "node:fs/promises";
import { fileURLToPath } from "node:url";

import { renderMermaid } from "@mermaid-js/mermaid-cli";
import puppeteer from "puppeteer";

const packageRoot = path.resolve(fileURLToPath(import.meta.url), "..", "..");

/** Folder every rendered chart lands in. Override with MERMAID_CHARTS_DIR. */
export const chartsDir = path.resolve(
  process.env.MERMAID_CHARTS_DIR || path.join(packageRoot, "charts"),
);

/** Read an integer env var, ignoring unset and unparseable values. */
export function envInt(name, fallback) {
  const value = Number.parseInt(process.env[name] ?? "", 10);
  return Number.isFinite(value) ? value : fallback;
}

/** Close the shared browser after this long with no renders. */
const BROWSER_IDLE_MS = envInt("MERMAID_BROWSER_IDLE_MS", 120_000);

let browserPromise = null;
let idleTimer = null;

async function getBrowser() {
  if (idleTimer) clearTimeout(idleTimer);
  if (!browserPromise) {
    browserPromise = puppeteer.launch({
      headless: true,
      executablePath: process.env.PUPPETEER_EXECUTABLE_PATH || undefined,
      args: ["--no-sandbox", "--disable-dev-shm-usage"],
    });
  }
  return browserPromise;
}

function scheduleBrowserShutdown() {
  if (idleTimer) clearTimeout(idleTimer);
  idleTimer = setTimeout(() => {
    idleTimer = null;
    closeBrowser();
  }, BROWSER_IDLE_MS);
  idleTimer.unref?.();
}

export async function closeBrowser() {
  const pending = browserPromise;
  browserPromise = null;
  if (idleTimer) {
    clearTimeout(idleTimer);
    idleTimer = null;
  }
  if (!pending) return;
  try {
    const browser = await pending;
    await browser.close();
  } catch {
    // browser already gone; nothing to clean up
  }
}

/** Turn a user-supplied chart name into a safe basename without extension. */
export function safeName(name, fallback = "chart") {
  const base = path.basename(String(name ?? "").trim());
  const cleaned = base
    .replace(/\.(mmd|mermaid|png|svg|pdf)$/i, "")
    .replace(/[^A-Za-z0-9._-]+/g, "-")
    .replace(/^[-.]+|[-.]+$/g, "");
  return cleaned || fallback;
}

function timestamp() {
  return new Date().toISOString().replace(/[:.]/g, "-").slice(0, 19);
}

async function uniquePath(dir, base, ext, overwrite) {
  const target = path.join(dir, `${base}.${ext}`);
  if (overwrite) return target;
  try {
    await fs.access(target);
  } catch {
    return target;
  }
  return path.join(dir, `${base}-${timestamp()}.${ext}`);
}

/**
 * Render Mermaid source and write it into the charts folder.
 *
 * @returns {Promise<{file: string, format: string, bytes: number, title: string|null, desc: string|null, data: Buffer}>}
 */
export async function renderToFile(definition, options = {}) {
  const {
    name = "chart",
    format = "png",
    theme = "default",
    background = "white",
    width = 1200,
    height = 800,
    scale = 2,
    outputDir = chartsDir,
    overwrite = false,
    config = {},
  } = options;

  const dir = path.resolve(outputDir);
  await fs.mkdir(dir, { recursive: true });

  const browser = await getBrowser();
  let result;
  try {
    result = await renderMermaid(browser, definition, format, {
      viewport: { width, height, deviceScaleFactor: scale },
      backgroundColor: background,
      mermaidConfig: { theme, ...config },
    });
  } finally {
    scheduleBrowserShutdown();
  }

  const data = Buffer.from(result.data);
  const file = await uniquePath(dir, safeName(name), format, overwrite);
  await fs.writeFile(file, data);

  return {
    file,
    format,
    bytes: data.length,
    title: result.title ?? null,
    desc: result.desc ?? null,
    data,
  };
}

/** Render without writing anything — used to check syntax. */
export async function validate(definition) {
  const browser = await getBrowser();
  try {
    await renderMermaid(browser, definition, "svg", {
      viewport: { width: 800, height: 600, deviceScaleFactor: 1 },
    });
    return { valid: true };
  } catch (err) {
    return { valid: false, error: err?.message || String(err) };
  } finally {
    scheduleBrowserShutdown();
  }
}

const SOURCE_EXT = new Set([".mmd", ".mermaid"]);
const IMAGE_EXT = new Set([".png", ".svg", ".pdf"]);

/** List the Mermaid sources and rendered charts inside a folder. */
export async function listFolder(dir) {
  const target = path.resolve(dir);
  let entries;
  try {
    entries = await fs.readdir(target, { withFileTypes: true });
  } catch (err) {
    if (err.code === "ENOENT") return { dir: target, sources: [], charts: [] };
    throw err;
  }

  const sources = [];
  const charts = [];
  for (const entry of entries) {
    if (!entry.isFile()) continue;
    const ext = path.extname(entry.name).toLowerCase();
    const bucket = SOURCE_EXT.has(ext)
      ? sources
      : IMAGE_EXT.has(ext)
        ? charts
        : null;
    if (!bucket) continue;
    const full = path.join(target, entry.name);
    const stat = await fs.stat(full);
    bucket.push({
      name: entry.name,
      path: full,
      bytes: stat.size,
      modified: stat.mtime.toISOString(),
    });
  }

  const byNewest = (a, b) => b.modified.localeCompare(a.modified);
  return { dir: target, sources: sources.sort(byNewest), charts: charts.sort(byNewest) };
}

export const MIME = {
  png: "image/png",
  svg: "image/svg+xml",
  pdf: "application/pdf",
};
