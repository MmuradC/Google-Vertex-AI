#!/usr/bin/env node
/** Renders every catalog template so a broken starter never reaches a user. */
import { CATALOG } from "../src/catalog.js";
import { closeBrowser, validate } from "../src/renderer.js";

const only = process.argv.slice(2);
const entries = only.length ? CATALOG.filter((e) => only.includes(e.id)) : CATALOG;

const failed = [];
for (const entry of entries) {
  const result = await validate(entry.template);
  if (result.valid) {
    console.log(`PASS  ${entry.id}`);
  } else {
    failed.push(entry.id);
    const reason = result.error.split("\n").slice(0, 4).join("\n        ");
    console.log(`FAIL  ${entry.id}\n        ${reason}`);
  }
}

await closeBrowser();
console.log(
  `\n${entries.length - failed.length}/${entries.length} templates render` +
    (failed.length ? `\nfailing: ${failed.join(", ")}` : ""),
);
process.exit(failed.length ? 1 : 0);
