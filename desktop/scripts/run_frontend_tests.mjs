import { execFileSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
// The JS API also works on Windows, where spawning node_modules/.bin/esbuild.cmd fails with EINVAL.
import { build } from "esbuild";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const desktopRoot = path.resolve(__dirname, "..");
const testsDir = path.join(desktopRoot, "src", "__tests__");

const testFiles = fs
  .readdirSync(testsDir)
  .filter((name) => name.endsWith(".test.ts"))
  .sort();

if (testFiles.length === 0) {
  console.log("No frontend unit tests found.");
  process.exit(0);
}

const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "sadou-fe-tests-"));
try {
  await build({
    absWorkingDir: desktopRoot,
    entryPoints: testFiles.map((name) => path.join(testsDir, name)),
    bundle: true,
    platform: "node",
    format: "esm",
    target: "node22",
    alias: { "@": path.join(desktopRoot, "src") },
    outdir: tmpDir,
    outExtension: { ".js": ".mjs" },
  });
  const outFiles = testFiles.map((name) => path.join(tmpDir, name.replace(/\.ts$/, ".mjs")));
  execFileSync(process.execPath, ["--test", ...outFiles], { stdio: "inherit" });
} finally {
  fs.rmSync(tmpDir, { recursive: true, force: true });
}
