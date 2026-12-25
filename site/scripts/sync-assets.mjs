import { copyFile, mkdir, readdir } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";
import sharp from "sharp";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const SITE_ROOT = path.resolve(__dirname, "..");
const REPO_ROOT = path.resolve(SITE_ROOT, "..");

const SRC_SCREENSHOTS = path.join(REPO_ROOT, "docs", "assets", "screenshots");
const SRC_PLATFORMS = path.join(REPO_ROOT, "desktop", "src", "assets", "platforms");
const SRC_PUBLIC = path.join(REPO_ROOT, "desktop", "public");
const NATIVE_ICONS = path.join(REPO_ROOT, "desktop", "src-tauri", "icons");

const DEST_SCREENSHOTS = path.join(SITE_ROOT, "src", "assets", "_synced", "screenshots");
const DEST_PLATFORMS = path.join(SITE_ROOT, "src", "assets", "_synced", "platforms");
const DEST_PUBLIC = path.join(SITE_ROOT, "public");

async function copyMatching(srcDir, destDir, ext) {
  await mkdir(destDir, { recursive: true });
  const entries = await readdir(srcDir);
  let count = 0;
  for (const name of entries) {
    if (!name.toLowerCase().endsWith(ext)) continue;
    await copyFile(path.join(srcDir, name), path.join(destDir, name));
    count += 1;
  }
  return count;
}

async function generateOgCover() {
  const heroPath = path.join(SRC_SCREENSHOTS, "hero-dashboard-light.webp");
  const width = 1200;
  const height = 630;
  const paddingX = 60;
  const paddingTop = 52;
  const maxShotWidth = width - paddingX * 2 - 280;
  const maxShotHeight = height - paddingTop - 40;

  const shotBuf = await sharp(heroPath)
    .resize({
      width: maxShotWidth,
      height: maxShotHeight,
      fit: "inside",
      withoutEnlargement: true,
    })
    .png()
    .toBuffer();

  const meta = await sharp(shotBuf).metadata();
  const shotW = meta.width ?? maxShotWidth;
  const shotH = meta.height ?? maxShotHeight;
  const left = width - paddingX - shotW;
  const top = Math.round((height - shotH) / 2) + 8;

  const bgSvg = Buffer.from(`
    <svg width="${width}" height="${height}" viewBox="0 0 ${width} ${height}" xmlns="http://www.w3.org/2000/svg">
      <defs>
        <radialGradient id="prism-left" cx="14%" cy="6%" r="55%">
          <stop offset="0%" stop-color="#67F89B" stop-opacity="0.2" />
          <stop offset="100%" stop-color="#67F89B" stop-opacity="0" />
        </radialGradient>
        <radialGradient id="prism-right" cx="88%" cy="10%" r="50%">
          <stop offset="0%" stop-color="#f59e0b" stop-opacity="0.14" />
          <stop offset="100%" stop-color="#f59e0b" stop-opacity="0" />
        </radialGradient>
        <pattern id="grid" width="40" height="40" patternUnits="userSpaceOnUse">
          <path d="M 40 0 L 0 0 0 40" fill="none" stroke="#e2e8f0" stroke-opacity="0.65" stroke-width="1" />
        </pattern>
      </defs>
      <rect width="${width}" height="${height}" fill="#f9fafc" />
      <rect width="${width}" height="${height}" fill="url(#grid)" />
      <rect width="${width}" height="${height}" fill="url(#prism-left)" />
      <rect width="${width}" height="${height}" fill="url(#prism-right)" />
      <text x="${left / 2}" y="448" font-family="sans-serif" font-weight="bold" font-size="66"
        text-anchor="middle" fill="#06372a">Sadou</text>
    </svg>
  `);

  const roundedMask = Buffer.from(`
    <svg width="${shotW}" height="${shotH}" xmlns="http://www.w3.org/2000/svg">
      <rect x="0" y="0" width="${shotW}" height="${shotH}" rx="18" ry="18" fill="#ffffff" />
    </svg>
  `);

  const maskedShot = await sharp(shotBuf)
    .composite([{ input: roundedMask, blend: "dest-in" }])
    .png()
    .toBuffer();

  const appIcon = await sharp(path.join(NATIVE_ICONS, "icon.png")).resize(242).png().toBuffer();
  await sharp(bgSvg)
    .composite([
      { input: maskedShot, left, top },
      { input: appIcon, left: Math.round(left / 2) - 121, top: 148 },
    ])
    .png({ compressionLevel: 9 })
    .toFile(path.join(DEST_PUBLIC, "og-cover.png"));

}

async function main() {
  const shotCount = await copyMatching(SRC_SCREENSHOTS, DEST_SCREENSHOTS, ".webp");
  const iconCount = await copyMatching(SRC_PLATFORMS, DEST_PLATFORMS, ".png");

  await mkdir(DEST_PUBLIC, { recursive: true });
  for (const fav of ["favicon.svg", "favicon.png"]) {
    await copyFile(path.join(SRC_PUBLIC, fav), path.join(DEST_PUBLIC, fav));
  }
  await copyFile(path.join(NATIVE_ICONS, "icon.ico"), path.join(DEST_PUBLIC, "favicon.ico"));
  // Remove the macOS desktop margin. iOS applies its own corner mask.
  await sharp(path.join(NATIVE_ICONS, "icon.png"))
    .extract({ left: 102, top: 102, width: 820, height: 820 })
    .resize(180)
    .flatten({ background: "#043628" })
    .png()
    .toFile(path.join(DEST_PUBLIC, "apple-touch-icon.png"));

  await generateOgCover();
  console.log(
    `[sync-assets] Synced ${shotCount} screenshots, ${iconCount} platform icons, favicons, apple-touch-icon.png, og-cover.png.`
  );
}

main().catch((err) => {
  console.error("[sync-assets] Failed:", err);
  process.exit(1);
});
