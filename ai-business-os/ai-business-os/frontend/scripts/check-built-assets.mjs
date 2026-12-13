// Fails the build if any url(...) in the built CSS points at a file that is
// not in dist/. Guards against assets that silently fall through to the SPA
// rewrite (index.html) in production, as the self-hosted fonts did.
import { existsSync, readdirSync, readFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";

const dist = resolve(process.argv[2] ?? "dist");
const cssFiles = readdirSync(join(dist, "assets")).filter((f) => f.endsWith(".css"));
const missing = [];
let checked = 0;
for (const file of cssFiles) {
  const css = readFileSync(join(dist, "assets", file), "utf8");
  for (const [, raw] of css.matchAll(/url\(\s*["']?([^"')]+)["']?\s*\)/g)) {
    if (/^(data:|https?:|#)/.test(raw)) continue;
    const target = raw.startsWith("/") ? join(dist, raw) : resolve(dirname(join(dist, "assets", file)), raw);
    checked += 1;
    if (!existsSync(target.split(/[?#]/)[0])) missing.push(`${file}: ${raw}`);
  }
}
if (missing.length) {
  console.error(`Unresolved CSS asset URLs (${missing.length}):\n  ${missing.join("\n  ")}`);
  process.exit(1);
}
console.log(`check-built-assets: ${checked} CSS asset URLs resolve`);
