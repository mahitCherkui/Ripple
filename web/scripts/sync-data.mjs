#!/usr/bin/env node
/**
 * Copies a real pipeline export into public/data/v1, where the site looks first.
 *   npm run sync-data                  # from ../data/export/v1 (the repo's default)
 *   npm run sync-data -- /path/to/v1   # from somewhere else
 * public/data/ is git-ignored: recorded data stays out of the repo.
 */
import { cpSync, existsSync, rmSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const from = resolve(process.argv[2] ?? join(here, "..", "..", "data", "export", "v1"));
const to = join(here, "..", "public", "data", "v1");

const required = ["stops.json", "incidents.json", "speeds.geojson", "scoreboard.json"];
const missing = required.filter((f) => !existsSync(join(from, f)));
if (!existsSync(from) || missing.length) {
  console.error(`No complete export at ${from}${missing.length ? ` (missing ${missing.join(", ")})` : ""}.`);
  console.error("Run the pipeline's exporter first, or pass the export folder as an argument.");
  process.exit(1);
}
rmSync(to, { recursive: true, force: true });
cpSync(from, to, { recursive: true });
console.log(`Copied ${from} → ${to}. The site will now use it instead of the sample.`);
