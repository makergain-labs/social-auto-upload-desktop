// Attach only the app icons to the cf build. Do not publish the entire desktop public directory.
import { copyFile, mkdir } from "node:fs/promises";

const assets = new URL("./.cloudflare/output/v1/workers/default/assets/", import.meta.url);
const desktop = new URL("../desktop/", import.meta.url);
await mkdir(assets, { recursive: true });
for (const file of ["favicon.svg", "favicon.png", "apple-touch-icon.png"]) {
  await copyFile(new URL("public/" + file, desktop), new URL(file, assets));
}
await copyFile(new URL("src-tauri/icons/icon.ico", desktop), new URL("favicon.ico", assets));
