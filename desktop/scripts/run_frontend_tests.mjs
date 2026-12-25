import { execFileSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const desktopRoot = path.resolve(__dirname, "..");
const testsDir = path.join(desktopRoot, "src", "__tests__");
const esbuildBin = path.join(
  desktopRoot,
  "node_modules",
  ".bin",
  process.platform === "win32" ? "esbuild.cmd" : "esbuild",
);

const testFiles = fs
  .readdirSync(testsDir)
  .filter((name) => name.endsWith(".test.ts"))
  .sort();

if (testFiles.length === 0) {
  console.log("No frontend unit tests found.");
  process.exit(0);
}

const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "sadou-fe-tests-"));
const outFiles = [];
try {
  for (const file of testFiles) {
    const entry = path.join(testsDir, file);
    const out = path.join(tmpDir, file.replace(/\.ts$/, ".mjs"));
    execFileSync(
      esbuildBin,
      [
        entry,
        "--bundle",
        "--platform=node",
        "--format=esm",
        "--target=node22",
        `--alias:@=${path.join(desktopRoot, "src")}`,
        `--outfile=${out}`,
      ],
      { cwd: desktopRoot, stdio: "inherit" },
    );
    outFiles.push(out);
  }
  execFileSync(process.execPath, ["--test", ...outFiles], { stdio: "inherit" });
} finally {
  fs.rmSync(tmpDir, { recursive: true, force: true });
}
