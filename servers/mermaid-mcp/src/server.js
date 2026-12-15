/** Builds the Mermaid MCP server. Transport-agnostic: see index.js (stdio)
 *  and http.js (streamable HTTP), which both connect to what this returns. */
import path from "node:path";
import fs from "node:fs/promises";

import { McpServer } from "@modelcontextprotocol/sdk/server/mcp.js";
import { z } from "zod";

import {
  MIME,
  chartsDir,
  listFolder,
  renderToFile,
  safeName,
  envInt,
  validate,
} from "./renderer.js";
import { CATALOG, CATALOG_BY_ID, pickDiagramType } from "./catalog.js";

/** How many diagram types to offer when the request is ambiguous. */
const SUGGESTION_COUNT = 5;

const DIAGRAM_IDS = CATALOG.map((entry) => entry.id);

/**
 * Above this size the image is not inlined in the tool result, only its path.
 * Set to 0 for clients that cannot take image content back through a tool result.
 */
const MAX_INLINE_BYTES = envInt("MERMAID_MAX_INLINE_BYTES", 4_000_000);

const renderOptions = {
  name: z
    .string()
    .optional()
    .describe("File name for the chart, without extension. Default: 'chart'."),
  format: z
    .enum(["png", "svg", "pdf"])
    .default("png")
    .describe("Output format. png is the only one shown inline."),
  theme: z
    .enum(["default", "dark", "forest", "neutral", "base"])
    .default("default")
    .describe("Mermaid theme."),
  background: z
    .string()
    .default("white")
    .describe("Background colour, e.g. 'white', '#0d1117', or 'transparent'."),
  width: z.number().int().min(100).max(8000).default(1200),
  height: z.number().int().min(100).max(8000).default(800),
  scale: z.number().min(1).max(5).default(2).describe("Device pixel ratio."),
  outputDir: z
    .string()
    .optional()
    .describe(`Folder to write into. Default: ${chartsDir}`),
  overwrite: z
    .boolean()
    .default(false)
    .describe("Overwrite an existing file instead of adding a timestamp suffix."),
  config: z
    .record(z.string(), z.unknown())
    .optional()
    .describe("Extra Mermaid config merged over the theme, e.g. {\"look\":\"handDrawn\"}."),
};

function errorResult(err) {
  return {
    isError: true,
    content: [{ type: "text", text: `Mermaid render failed: ${err?.message || String(err)}` }],
  };
}

async function chartResult(rendered) {
  const rel = path.relative(process.cwd(), rendered.file);
  const lines = [
    `Saved ${rendered.format.toUpperCase()} chart: ${rendered.file}`,
    `Folder: ${path.dirname(rendered.file)}`,
    `Size: ${(rendered.bytes / 1024).toFixed(1)} KB`,
  ];
  if (rendered.title) lines.push(`Title: ${rendered.title}`);
  if (!rel.startsWith("..")) lines.push(`Relative path: ${rel}`);

  const content = [{ type: "text", text: lines.join("\n") }];
  if (rendered.format === "png" && rendered.bytes <= MAX_INLINE_BYTES) {
    content.push({
      type: "image",
      mimeType: MIME.png,
      data: rendered.data.toString("base64"),
    });
  } else if (rendered.format === "svg") {
    content.push({ type: "text", text: rendered.data.toString("utf8") });
  }
  return { content };
}

/**
 * "code" mode: hand the diagram source back in a ```mermaid fence and let the chat
 * UI draw it. Chat clients that render Mermaid themselves (the llama.cpp Web UI,
 * among others) show it inline, and nothing touches Chromium or the disk.
 */
export const CODE_ONLY = (process.env.MERMAID_OUTPUT || "file").toLowerCase() === "code";

function codeResult(code) {
  return { content: [{ type: "text", text: `\`\`\`mermaid\n${code.trim()}\n\`\`\`` }] };
}

/** Deliver a finished diagram the way this server is configured to. */
async function deliverChart(code, options = {}) {
  if (CODE_ONLY) return codeResult(code);
  return chartResult(await renderToFile(code, options));
}

/** A fresh server instance. HTTP sessions each need their own. */
export function createMermaidServer() {
  const server = new McpServer(
    { name: "mermaid-mcp", version: "1.0.0" },
    {
      instructions:
        (CODE_ONLY
          ? "Picks a Mermaid diagram type for a request and returns the finished diagram " +
            "as a ```mermaid code block for this chat to render inline. No files are " +
            "written. Show the returned block to the user as-is — do not describe it, " +
            "re-type it, or claim it was saved anywhere.\n\n"
          : "Picks a Mermaid diagram type for a request and renders it to an image file in a " +
            `charts folder (default ${chartsDir}), returning the PNG inline for display.\n\n`) +
        "When the user asks to 'visualize with Mermaid' (or anything like it), call `visualize` " +
        "FIRST with their request text and no code. It either names the diagram type to use, or " +
        `returns ${SUGGESTION_COUNT} recommended types — in that case ask the user to choose one, ` +
        "do not pick for them. Then write the diagram in that type's syntax and call `visualize` " +
        "again with `code` and `type` to render it.\n\n" +
        `Covers all ${DIAGRAM_IDS.length} diagram types this Mermaid build supports: ` +
        `${DIAGRAM_IDS.join(", ")}. Use render_chart when the diagram type is already settled, ` +
        "render_chart_file / render_folder for .mmd files on disk, show_chart to redisplay a " +
        "chart that was already rendered.",
    },
  );

  /** Ask the user to pick a type. Falls back to null when the client can't elicit. */
  async function askUserToChoose(request, candidates) {
    const capabilities = server.server.getClientCapabilities?.();
    if (!capabilities?.elicitation) return null;

    try {
      const response = await server.server.elicitInput({
        message:
          `"${request}" could be drawn several ways. Which Mermaid diagram should I use?\n\n` +
          candidates.map((c) => `${c.label} — ${c.use}`).join("\n"),
        requestedSchema: {
          type: "object",
          properties: {
            diagram: {
              type: "string",
              title: "Diagram type",
              description: "Which diagram to draw",
              enum: candidates.map((c) => c.id),
              enumNames: candidates.map((c) => `${c.label} — ${c.use}`),
            },
          },
          required: ["diagram"],
        },
      });
      if (response.action === "accept" && response.content?.diagram) {
        return String(response.content.diagram);
      }
    } catch {
      // Client declared elicitation but could not deliver it; fall back to text.
    }
    return null;
  }

  function scaffoldResult(entry, request, extra = []) {
    return {
      content: [
        {
          type: "text",
          text: [
            `Diagram type: ${entry.label} (${entry.id})`,
            `Best for: ${entry.use}`,
            `Starts with: ${entry.header}`,
            "",
            "Starter syntax — replace the contents with the real subject",
            `(${request ? `"${request}"` : "the user's request"}), then call visualize again`,
            `with type: "${entry.id}" and your finished code:`,
            "",
            "```mermaid",
            entry.template,
            "```",
            ...extra,
          ].join("\n"),
        },
      ],
    };
  }

  function choiceResult(request, candidates) {
    const lines = candidates.map(
      (c, i) => `${i + 1}. ${c.label} (${c.id}) — ${c.use}`,
    );
    return {
      content: [
        {
          type: "text",
          text: [
            `"${request}" is ambiguous — ${candidates.length} diagram types could fit:`,
            "",
            ...lines,
            "",
            "Ask the user which one they want (offer these by number), then call visualize",
            "again with that `type`. Do not choose on their behalf.",
          ].join("\n"),
        },
      ],
    };
  }

  server.registerTool(
    "visualize",
    {
      title: "Visualize with Mermaid",
      description:
        "Entry point for 'visualize this with Mermaid'. Works out which diagram type fits " +
        `the request; if it is not sure, returns ${SUGGESTION_COUNT} recommended types for the ` +
        "user to choose between. Pass `code` once the diagram is written to " +
        (CODE_ONLY ? "get it back as a renderable block." : "render it."),
      inputSchema: {
        request: z
          .string()
          .describe("What the user wants visualized, in their own words."),
        code: z
          .string()
          .optional()
          .describe("Finished Mermaid source. Omit on the first call to get a type + template."),
        type: z
          .enum(DIAGRAM_IDS)
          .optional()
          .describe("Force a diagram type — use the one the user picked."),
        ...renderOptions,
      },
    },
    async ({ request, code, type, ...opts }) => {
      try {
        // Code in hand means the type question is already settled — just draw it.
        if (code) {
          return await deliverChart(code, {
            ...opts,
            name: opts.name ?? safeName(type || request || "chart"),
          });
        }

        if (type) return scaffoldResult(CATALOG_BY_ID.get(type), request);

        const { confident, best, ranked } = pickDiagramType(request);
        if (confident) {
          return scaffoldResult(CATALOG_BY_ID.get(best.id), request, [
            "",
            `Matched on: ${best.matched.slice(0, 5).join(", ")}. If that reads wrong, call`,
            "suggest_diagram for the alternatives.",
          ]);
        }

        const candidates = ranked.slice(0, SUGGESTION_COUNT).map((entry) => ({
          id: entry.id,
          label: entry.label,
          use: entry.use,
        }));

        const chosen = await askUserToChoose(request, candidates);
        if (chosen && CATALOG_BY_ID.has(chosen)) {
          return scaffoldResult(CATALOG_BY_ID.get(chosen), request, [
            "",
            "The user picked this one.",
          ]);
        }

        return choiceResult(request, candidates);
      } catch (err) {
        return errorResult(err);
      }
    },
  );

  server.registerTool(
    "suggest_diagram",
    {
      title: "Suggest a diagram type",
      description:
        "Rank Mermaid diagram types against a request without rendering anything. " +
        "Use to offer the user alternatives.",
      inputSchema: {
        request: z.string().describe("What the user wants visualized."),
        limit: z
          .number()
          .int()
          .min(1)
          .max(CATALOG.length)
          .default(SUGGESTION_COUNT)
          .describe("How many suggestions to return."),
      },
    },
    async ({ request, limit }) => {
      const { confident, best, ranked } = pickDiagramType(request);
      const lines = ranked.slice(0, limit).map((entry, i) => {
        const why = entry.matched.length ? ` [matched: ${entry.matched.slice(0, 4).join(", ")}]` : "";
        return `${i + 1}. ${entry.label} (${entry.id}) — ${entry.use}${why}`;
      });
      return {
        content: [
          {
            type: "text",
            text: [
              confident
                ? `Confident pick: ${best.label} (${best.id}).`
                : "No clear winner — ask the user to choose from these:",
              "",
              ...lines,
            ].join("\n"),
          },
        ],
      };
    },
  );

  server.registerTool(
    "list_diagram_types",
    {
      title: "List Mermaid diagram types",
      description:
        "Every diagram type this server can render, what each is for, and its starter syntax.",
      inputSchema: {
        id: z
          .enum(DIAGRAM_IDS)
          .optional()
          .describe("Show the full template for one type instead of the summary list."),
      },
    },
    async ({ id }) => {
      if (id) {
        const entry = CATALOG_BY_ID.get(id);
        return {
          content: [
            {
              type: "text",
              text: `${entry.label} (${entry.id})\n${entry.use}\n\n\`\`\`mermaid\n${entry.template}\n\`\`\``,
            },
          ],
        };
      }
      return {
        content: [
          {
            type: "text",
            text: [
              `${CATALOG.length} diagram types:`,
              "",
              ...CATALOG.map((e) => `- ${e.id} — ${e.label}: ${e.use} (starts with \`${e.header}\`)`),
            ].join("\n"),
          },
        ],
      };
    },
  );

  server.registerTool(
    "render_chart",
    {
      title: "Render Mermaid chart",
      description:
        CODE_ONLY
          ? "Return Mermaid diagram source as a ```mermaid block for the chat to render inline. Writes no file."
          : "Render Mermaid diagram source to an image in the charts folder and show it inline.",
      inputSchema: {
        code: z.string().describe("Mermaid diagram source, e.g. 'graph TD; A-->B;'"),
        ...renderOptions,
      },
    },
    async ({ code, ...opts }) => {
      try {
        return await deliverChart(code, opts);
      } catch (err) {
        return errorResult(err);
      }
    },
  );

  server.registerTool(
    "render_chart_file",
    {
      title: "Render Mermaid file",
      description: "Render a .mmd/.mermaid file from disk into the charts folder.",
      inputSchema: {
        input: z.string().describe("Path to a .mmd or .mermaid file."),
        ...renderOptions,
      },
    },
    async ({ input, ...opts }) => {
      try {
        const source = path.resolve(input);
        const code = await fs.readFile(source, "utf8");
        return await deliverChart(code, {
          ...opts,
          name: opts.name ?? safeName(path.basename(source)),
        });
      } catch (err) {
        return errorResult(err);
      }
    },
  );

  server.registerTool(
    "render_folder",
    {
      title: "Render a folder of Mermaid files",
      description:
        "Render every .mmd/.mermaid file in a folder. Returns one image per diagram.",
      inputSchema: {
        dir: z.string().optional().describe(`Folder of sources. Default: ${chartsDir}`),
        format: renderOptions.format,
        theme: renderOptions.theme,
        background: renderOptions.background,
        width: renderOptions.width,
        height: renderOptions.height,
        scale: renderOptions.scale,
        outputDir: renderOptions.outputDir,
        overwrite: z
          .boolean()
          .default(true)
          .describe("Overwrite previous renders of the same source. Default: true."),
      },
    },
    async ({ dir, ...opts }) => {
      try {
        const sourceDir = path.resolve(dir || chartsDir);
        const { sources } = await listFolder(sourceDir);
        if (sources.length === 0) {
          return {
            content: [
              { type: "text", text: `No .mmd or .mermaid files found in ${sourceDir}` },
            ],
          };
        }

        const content = [];
        const failures = [];
        for (const source of sources) {
          try {
            const code = await fs.readFile(source.path, "utf8");
            const parts = await deliverChart(code, {
              ...opts,
              name: safeName(source.name),
              outputDir: opts.outputDir || sourceDir,
            });
            content.push(...parts.content);
          } catch (err) {
            failures.push(`${source.name}: ${err?.message || String(err)}`);
          }
        }

        content.unshift({
          type: "text",
          text:
            `Rendered ${sources.length - failures.length}/${sources.length} diagrams from ${sourceDir}` +
            (failures.length ? `\nFailed:\n- ${failures.join("\n- ")}` : ""),
        });
        return { content, isError: failures.length === sources.length };
      } catch (err) {
        return errorResult(err);
      }
    },
  );

  server.registerTool(
    "list_charts",
    {
      title: "List charts",
      description: "List Mermaid sources and rendered charts in a folder.",
      inputSchema: {
        dir: z.string().optional().describe(`Folder to list. Default: ${chartsDir}`),
      },
    },
    async ({ dir }) => {
      try {
        const { dir: resolved, sources, charts } = await listFolder(dir || chartsDir);
        const fmt = (items) =>
          items.length
            ? items
                .map((f) => `  ${f.name}  (${(f.bytes / 1024).toFixed(1)} KB, ${f.modified})`)
                .join("\n")
            : "  (none)";
        return {
          content: [
            {
              type: "text",
              text: `${resolved}\n\nSources:\n${fmt(sources)}\n\nRendered charts:\n${fmt(charts)}`,
            },
          ],
        };
      } catch (err) {
        return errorResult(err);
      }
    },
  );

  server.registerTool(
    "show_chart",
    {
      title: "Show a rendered chart",
      description: "Display an already rendered chart image (png or svg) from disk.",
      inputSchema: {
        file: z
          .string()
          .describe("Path to the image, or just its file name inside the charts folder."),
      },
    },
    async ({ file }) => {
      try {
        const candidate = path.isAbsolute(file) || file.includes(path.sep)
          ? path.resolve(file)
          : path.join(chartsDir, file);
        const ext = path.extname(candidate).toLowerCase().slice(1);
        const data = await fs.readFile(candidate);

        const content = [
          {
            type: "text",
            text: `${candidate} (${(data.length / 1024).toFixed(1)} KB)`,
          },
        ];
        if (ext === "png" && data.length <= MAX_INLINE_BYTES) {
          content.push({ type: "image", mimeType: MIME.png, data: data.toString("base64") });
        } else if (ext === "svg") {
          content.push({ type: "text", text: data.toString("utf8") });
        } else {
          content.push({
            type: "text",
            text: `Cannot display ${ext || "this file"} inline — open the path above.`,
          });
        }
        return { content };
      } catch (err) {
        return errorResult(err);
      }
    },
  );

  server.registerTool(
    "validate_chart",
    {
      title: "Validate Mermaid syntax",
      description: "Check whether Mermaid source renders, without writing a file.",
      inputSchema: { code: z.string().describe("Mermaid diagram source.") },
    },
    async ({ code }) => {
      const result = await validate(code);
      return {
        isError: !result.valid,
        content: [
          {
            type: "text",
            text: result.valid ? "Valid Mermaid syntax." : `Invalid Mermaid syntax:\n${result.error}`,
          },
        ],
      };
    },
  );


  return server;
}
