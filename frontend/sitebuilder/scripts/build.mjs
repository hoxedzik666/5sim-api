import { spawnSync } from "node:child_process";
import { createRequire } from "node:module";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const require = createRequire(import.meta.url);
const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const arch = process.arch === "x64" ? "x64" : process.arch === "arm64" ? "arm64" : "";

if (process.platform !== "linux" || !arch) {
  console.error("sitebuilder build supports Linux x64 and arm64 only");
  process.exit(2);
}

const binary = require.resolve(`@esbuild/linux-${arch}/bin/esbuild`);
const result = spawnSync(binary, [
  "src/main.jsx",
  "--bundle",
  "--minify",
  "--target=es2020",
  "--jsx=automatic",
  '--define:process.env.NODE_ENV="production"',
  "--outfile=../../app/static/js/site-builder/app.js",
], { cwd: root, stdio: "inherit" });

if (result.error) {
  console.error(`sitebuilder build failed: ${result.error.message}`);
  process.exit(1);
}
process.exit(result.status ?? 1);
