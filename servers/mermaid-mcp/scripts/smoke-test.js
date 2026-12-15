#!/usr/bin/env node
/** Starts the server over stdio and exercises every tool, including the choice flow. */
import path from "node:path";
import { fileURLToPath } from "node:url";

import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StdioClientTransport } from "@modelcontextprotocol/sdk/client/stdio.js";
import { ElicitRequestSchema } from "@modelcontextprotocol/sdk/types.js";

const packageRoot = path.resolve(fileURLToPath(import.meta.url), "..", "..");
const serverPath = path.join(packageRoot, "src", "index.js");

const fullText = (result) =>
  result.content
    .filter((c) => c.type === "text")
    .map((c) => c.text)
    .join("\n");

const summarize = (result) =>
  result.content
    .map((c) =>
      c.type === "image"
        ? `[image ${c.mimeType} ${Math.round((c.data.length * 3) / 4 / 1024)} KB]`
        : c.text.length > 400
          ? `${c.text.slice(0, 400)}…`
          : c.text,
    )
    .join("\n");

// Stand in for the user picking from the offered list.
let elicited = null;
const client = new Client(
  { name: "smoke-test", version: "1.0.0" },
  { capabilities: { elicitation: {} } },
);
client.setRequestHandler(ElicitRequestSchema, async (request) => {
  const options = request.params.requestedSchema.properties.diagram.enum;
  elicited = { message: request.params.message, options };
  return { action: "accept", content: { diagram: options[0] } };
});

await client.connect(new StdioClientTransport({ command: process.execPath, args: [serverPath] }));

const tools = await client.listTools();
console.log("tools:", tools.tools.map((t) => t.name).join(", "), "\n");

const flowchart = `flowchart LR
  A[Client] --> B{MCP server}
  B --> C[(charts/)]
  B --> D[Inline PNG]`;

const cases = [
  // Type selection: clear request resolves without asking the user.
  {
    tool: "visualize",
    args: { request: "visualize the login flow between the client and the server" },
    expect: (r) => fullText(r).includes("(sequence)") && elicited === null,
  },
  // Vague request must reach the user rather than being guessed at.
  {
    tool: "visualize",
    args: { request: "visualize this" },
    expect: (r) =>
      elicited?.options.length === 5 && fullText(r).includes("The user picked this one."),
  },
  { tool: "suggest_diagram", args: { request: "how the team is doing" } },
  { tool: "list_diagram_types", args: {} },
  { tool: "list_diagram_types", args: { id: "wardley" } },
  // Rendering.
  {
    tool: "visualize",
    args: {
      request: "the render pipeline",
      type: "flowchart",
      code: flowchart,
      name: "smoke-visualize",
      overwrite: true,
    },
    expect: (r) => r.content.some((c) => c.type === "image"),
  },
  { tool: "validate_chart", args: { code: "graph TD; A-->B;" } },
  { tool: "validate_chart", args: { code: "graph TD; A--" }, wantError: true },
  {
    tool: "render_chart",
    args: { code: flowchart, name: "smoke-flowchart", overwrite: true },
  },
  { tool: "render_folder", args: { dir: path.join(packageRoot, "examples") } },
  { tool: "list_charts", args: {} },
  { tool: "show_chart", args: { file: "smoke-flowchart.png" } },
];

let failures = 0;
for (const { tool, args, expect, wantError = false } of cases) {
  elicited = null;
  const result = await client.callTool({ name: tool, arguments: args });
  const ok = Boolean(result.isError) === wantError && (!expect || expect(result));
  if (!ok) failures++;
  console.log(`${ok ? "PASS" : "FAIL"} ${tool}\n${summarize(result)}\n`);
}

await client.close();

// Clients without elicitation must still get the choice list, as text, so the
// assistant can put the same question to the user itself.
const plainClient = new Client({ name: "smoke-test-no-elicit", version: "1.0.0" });
await plainClient.connect(
  new StdioClientTransport({ command: process.execPath, args: [serverPath] }),
);
const fallback = await plainClient.callTool({
  name: "visualize",
  arguments: { request: "visualize this" },
});
const text = fullText(fallback);
const listed = (text.match(/^\d\. /gm) || []).length;
const fallbackOk = listed === 5 && text.includes("Do not choose on their behalf");
if (!fallbackOk) failures++;
console.log(`${fallbackOk ? "PASS" : "FAIL"} visualize (no elicitation support)\n${text}\n`);
await plainClient.close();

console.log(failures ? `${failures} case(s) failed` : "all cases passed");
process.exit(failures ? 1 : 0);
