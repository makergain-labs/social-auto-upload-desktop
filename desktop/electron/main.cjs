"use strict";

const fs = require("node:fs");
const http = require("node:http");
const net = require("node:net");
const os = require("node:os");
const path = require("node:path");
const { spawn } = require("node:child_process");
const {
  app,
  BrowserWindow,
  Menu,
  Tray,
  ipcMain,
  nativeImage,
  protocol,
  shell,
} = require("electron");
const keychain = require("./keychain.cjs");
const { EmbeddedBrowserTabsManager } = require("./browserTabs.cjs");

const APP_SCHEME = "sadou";
const APP_HOST = "app";
const APP_ORIGIN = `${APP_SCHEME}://${APP_HOST}`;
const DEV_URL = (process.env.SADOU_ELECTRON_DEV_URL || "").trim();
const DIST_DIR = path.resolve(__dirname, "..", "dist");
const REPO_ROOT = path.resolve(__dirname, "..", "..");

// Register privileged scheme before app is ready.
protocol.registerSchemesAsPrivileged([
  {
    scheme: APP_SCHEME,
    privileges: {
      standard: true,
      secure: true,
      supportFetchAPI: true,
      corsEnabled: true,
      stream: true,
    },
  },
]);

const MIME_TYPES = {
  ".html": "text/html; charset=utf-8",
  ".js": "text/javascript; charset=utf-8",
  ".mjs": "text/javascript; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".json": "application/json; charset=utf-8",
  ".svg": "image/svg+xml",
  ".png": "image/png",
  ".jpg": "image/jpeg",
  ".jpeg": "image/jpeg",
  ".webp": "image/webp",
  ".ico": "image/x-icon",
  ".woff": "font/woff",
  ".woff2": "font/woff2",
  ".ttf": "font/ttf",
};

const APP_CSP = [
  "default-src 'self'",
  "script-src 'self'",
  "style-src 'self' 'unsafe-inline'",
  "img-src 'self' data: blob: https: http://127.0.0.1:*",
  "font-src 'self' data:",
  "media-src 'self' blob: http://127.0.0.1:*",
  "connect-src 'self' http://127.0.0.1:* ws://localhost:* http://localhost:*",
  "object-src 'none'",
  "base-uri 'self'",
  "frame-ancestors 'none'",
].join("; ");

let mainWindow = null;
let tray = null;
let tabsManager = null;
let spawnedDaemon = null;
let isQuitting = false;

function platformHomeDir() {
  if (process.platform === "win32" && process.env.USERPROFILE) {
    return process.env.USERPROFILE;
  }
  return os.homedir();
}

function sadouHome() {
  for (const key of ["SADOU_HOME", "SAU_DESKTOP_HOME"]) {
    const raw = (process.env[key] || "").trim();
    if (!raw) continue;
    if (raw === "~") return platformHomeDir();
    if (raw.startsWith("~/") || raw.startsWith("~\\")) {
      return path.join(platformHomeDir(), raw.slice(2));
    }
    return raw;
  }
  const primary = path.join(platformHomeDir(), ".sadou");
  const legacy = path.join(platformHomeDir(), ".sau-desktop");
  if (!fs.existsSync(primary) && fs.existsSync(legacy)) {
    return legacy;
  }
  return primary;
}

function readDaemonInfo() {
  const dir = sadouHome();
  const infoPath = path.join(dir, "daemon.json");
  const tokenPath = path.join(dir, "daemon.token");
  if (!fs.existsSync(infoPath) || !fs.existsSync(tokenPath)) {
    throw new Error("未找到 daemon.json 或 daemon.token");
  }
  const info = JSON.parse(fs.readFileSync(infoPath, "utf-8"));
  const port = Number(info.port || 0);
  if (!port) {
    throw new Error("daemon.json 端口无效");
  }
  const token = fs.readFileSync(tokenPath, "utf-8").trim();
  if (!token) {
    throw new Error("daemon.token 为空");
  }
  return {
    host: String(info.host || "127.0.0.1"),
    port,
    token,
  };
}

function isPortReachable(host, port, timeoutMs = 200) {
  return new Promise((resolve) => {
    const socket = net.createConnection({ host, port });
    let done = false;
    const finish = (ok) => {
      if (done) return;
      done = true;
      socket.destroy();
      resolve(ok);
    };
    socket.setTimeout(timeoutMs);
    socket.once("connect", () => finish(true));
    socket.once("timeout", () => finish(false));
    socket.once("error", () => finish(false));
  });
}

async function waitForDaemonConnection(maxWaitMs = 15000) {
  const deadline = Date.now() + maxWaitMs;
  while (Date.now() < deadline) {
    try {
      const conn = readDaemonInfo();
      if (await isPortReachable(conn.host, conn.port)) {
        return conn;
      }
    } catch {
      // daemon still starting
    }
    await new Promise((r) => setTimeout(r, 150));
  }
  throw new Error("等待本地 Python 控制面启动超时");
}

function callDaemon(method, apiPath, body) {
  return new Promise((resolve, reject) => {
    let conn;
    try {
      conn = readDaemonInfo();
    } catch (err) {
      reject(err);
      return;
    }
    const payload = body !== undefined ? Buffer.from(JSON.stringify(body), "utf-8") : null;
    const headers = {
      Authorization: `Bearer ${conn.token}`,
    };
    if (payload) {
      headers["Content-Type"] = "application/json";
      headers["Content-Length"] = String(payload.length);
    }
    const req = http.request(
      {
        hostname: conn.host,
        port: conn.port,
        path: apiPath,
        method,
        headers,
        timeout: 15000,
      },
      (res) => {
        const chunks = [];
        res.on("data", (chunk) => chunks.push(chunk));
        res.on("end", () => {
          const text = Buffer.concat(chunks).toString("utf-8");
          let parsed = null;
          try {
            parsed = text ? JSON.parse(text) : {};
          } catch {
            parsed = { raw: text };
          }
          if (res.statusCode >= 200 && res.statusCode < 300) {
            resolve(parsed);
          } else {
            const detail =
              parsed && typeof parsed === "object" && parsed.detail
                ? String(parsed.detail)
                : `HTTP ${res.statusCode}`;
            reject(new Error(detail));
          }
        });
      },
    );
    req.on("timeout", () => req.destroy(new Error("请求本地服务超时")));
    req.on("error", reject);
    if (payload) req.write(payload);
    req.end();
  });
}

function resolveEmbeddedPython() {
  const candidates = [
    path.join(process.resourcesPath || "", "embedded-python"),
    path.join(process.resourcesPath || "", "resources", "embedded-python"),
  ];
  for (const root of candidates) {
    if (!root) continue;
    const exe =
      process.platform === "win32"
        ? path.join(root, "python.exe")
        : path.join(root, "bin", "python3");
    if (fs.existsSync(exe)) {
      return { root, exe };
    }
  }
  return null;
}

async function ensurePythonDaemon() {
  try {
    const conn = readDaemonInfo();
    if (await isPortReachable(conn.host, conn.port)) {
      return;
    }
  } catch {
    // not running yet
  }

  const embedded = resolveEmbeddedPython();
  const venvPy =
    process.platform === "win32"
      ? path.join(REPO_ROOT, "backend", ".venv", "Scripts", "python.exe")
      : path.join(REPO_ROOT, "backend", ".venv", "bin", "python3");

  let cmd;
  let args;
  let cwd;
  const env = { ...process.env, PYTHONNOUSERSITE: "1" };

  if (embedded) {
    cmd = embedded.exe;
    args = ["-m", "sadou.daemon", "--port", "0"];
    cwd = embedded.root;
    env.PYTHONDONTWRITEBYTECODE = "1";
  } else if (fs.existsSync(venvPy)) {
    cmd = venvPy;
    args = ["-m", "sadou.daemon", "--port", "0"];
    cwd = REPO_ROOT;
  } else {
    cmd = "uv";
    args = ["run", "--directory", path.join(REPO_ROOT, "backend"), "sadou-daemon", "--port", "0"];
    cwd = REPO_ROOT;
  }

  const child = spawn(cmd, args, {
    cwd,
    env,
    stdio: "ignore",
    windowsHide: true,
  });
  spawnedDaemon = child;
  child.once("exit", () => {
    if (spawnedDaemon === child) spawnedDaemon = null;
  });
}

async function shutdownSpawnedDaemon() {
  if (!spawnedDaemon) return;
  const child = spawnedDaemon;
  spawnedDaemon = null;
  try {
    await callDaemon("POST", "/api/v1/daemon/shutdown");
  } catch {
    // ignore
  }
  const deadline = Date.now() + 2500;
  while (Date.now() < deadline && child.exitCode === null) {
    await new Promise((r) => setTimeout(r, 50));
  }
  if (child.exitCode === null) {
    try {
      child.kill("SIGTERM");
    } catch {
      // ignore
    }
  }
}

function registerAppProtocol() {
  protocol.handle(APP_SCHEME, async (request) => {
    let parsed;
    try {
      parsed = new URL(request.url);
    } catch {
      return new Response("Bad Request", { status: 400 });
    }
    if (parsed.hostname !== APP_HOST) {
      return new Response("Forbidden", { status: 403 });
    }
    let relPath = decodeURIComponent(parsed.pathname || "/");
    if (relPath === "/" || relPath === "") {
      relPath = "/index.html";
    }
    const candidate = path.resolve(DIST_DIR, `.${relPath}`);
    const isInside = candidate === DIST_DIR || candidate.startsWith(DIST_DIR + path.sep);
    if (!isInside) {
      return new Response("Forbidden", { status: 403 });
    }
    let filePath = candidate;
    if (!fs.existsSync(filePath) || fs.statSync(filePath).isDirectory()) {
      // SPA fallback only for extension-less routes
      if (!path.extname(relPath)) {
        filePath = path.join(DIST_DIR, "index.html");
      } else {
        return new Response("Not Found", { status: 404 });
      }
    }
    const ext = path.extname(filePath).toLowerCase();
    const contentType = MIME_TYPES[ext] || "application/octet-stream";
    const data = fs.readFileSync(filePath);
    const headers = {
      "Content-Type": contentType,
      "X-Content-Type-Options": "nosniff",
    };
    if (ext === ".html") {
      headers["Content-Security-Policy"] = APP_CSP;
    }
    return new Response(data, { status: 200, headers });
  });
}

function isAllowedAppOrigin(rawUrl) {
  try {
    const target = new URL(String(rawUrl || ""));
    if (target.origin === APP_ORIGIN) return true;
    if (DEV_URL) {
      const dev = new URL(DEV_URL);
      return target.origin === dev.origin;
    }
    return false;
  } catch {
    return false;
  }
}

function assertMainSender(event) {
  if (!mainWindow || mainWindow.isDestroyed() || event.sender !== mainWindow.webContents) {
    throw new Error("拒绝非主界面的 IPC 调用");
  }
}

function registerIpcHandlers() {
  const handle = (channel, fn) => {
    ipcMain.handle(channel, async (event, ...args) => {
      assertMainSender(event);
      return fn(...args);
    });
  };

  handle("daemon:get-connection", () => waitForDaemonConnection());
  handle("keychain:supported", () => keychain.isSupported());
  handle("keychain:set", (account, secret) => keychain.keychainSet(sadouHome(), account, secret));
  handle("keychain:get", (account) => keychain.keychainGet(sadouHome(), account));
  handle("keychain:delete", (account) => keychain.keychainDelete(sadouHome(), account));
  handle("app:quit", () => {
    isQuitting = true;
    app.quit();
  });
  handle("app:open-external-url", async (rawUrl) => {
    const trimmed = String(rawUrl || "").trim();
    if (!/^https?:\/\//i.test(trimmed) || /[\r\n\0]/.test(trimmed)) {
      throw new Error("仅支持打开 http/https 链接");
    }
    await shell.openExternal(trimmed);
    return { ok: true };
  });

  handle("browser-tabs:open", (accountId, url) => tabsManager.open(accountId, url));
  handle("browser-tabs:list", () => tabsManager.list());
  handle("browser-tabs:activate", (accountId) => tabsManager.activate(accountId));
  handle("browser-tabs:hide-all", () => tabsManager.hideAll());
  handle("browser-tabs:reload", (accountId) => tabsManager.reload(accountId));
  handle("browser-tabs:go-back", (accountId) => tabsManager.goBack(accountId));
  handle("browser-tabs:go-forward", (accountId) => tabsManager.goForward(accountId));
  handle("browser-tabs:sync-session", (accountId) => tabsManager.syncSession(accountId));
  handle("browser-tabs:close", (accountId) => tabsManager.close(accountId));
  handle("browser-tabs:close-all", () => tabsManager.closeAll());
  handle("browser-tabs:set-bounds", (rect) => tabsManager.setBounds(rect));
  handle("browser-tabs:set-overlay-hidden", (hidden) => tabsManager.setOverlayHidden(hidden));
}

function createTray() {
  const iconsDir = path.join(REPO_ROOT, "desktop", "src-tauri", "icons");
  const iconFile =
    process.platform === "darwin"
      ? path.join(iconsDir, "tray-icon-macos.png")
      : path.join(iconsDir, "tray-icon.png");
  if (!fs.existsSync(iconFile)) return;
  const img = nativeImage.createFromPath(iconFile);
  if (process.platform === "darwin") {
    img.setTemplateImage(true);
  }
  tray = new Tray(img);
  tray.setToolTip("撒豆自动投稿 (Sadou)");
  const menu = Menu.buildFromTemplate([
    {
      label: "打开主界面",
      click: () => {
        if (mainWindow && !mainWindow.isDestroyed()) {
          mainWindow.show();
          mainWindow.focus();
        }
      },
    },
    { type: "separator" },
    {
      label: "退出 撒豆自动投稿",
      click: () => {
        isQuitting = true;
        app.quit();
      },
    },
  ]);
  tray.setContextMenu(menu);
  tray.on("click", () => {
    if (mainWindow && !mainWindow.isDestroyed()) {
      mainWindow.show();
      mainWindow.focus();
    }
  });
}

function createMainWindow() {
  mainWindow = new BrowserWindow({
    title: "Sadou",
    width: 1320,
    height: 840,
    minWidth: 960,
    minHeight: 640,
    show: true,
    webPreferences: {
      preload: path.join(__dirname, "preload.cjs"),
      nodeIntegration: false,
      contextIsolation: true,
      sandbox: true,
      webSecurity: true,
      allowRunningInsecureContent: false,
      experimentalFeatures: false,
    },
  });

  tabsManager = new EmbeddedBrowserTabsManager({
    mainWindow,
    callDaemon,
  });

  const wc = mainWindow.webContents;
  wc.on("will-navigate", (event, url) => {
    if (!isAllowedAppOrigin(url)) {
      event.preventDefault();
      if (/^https?:\/\//i.test(url)) {
        void shell.openExternal(url);
      }
    }
  });
  wc.setWindowOpenHandler(({ url }) => {
    if (/^https?:\/\//i.test(url)) {
      void shell.openExternal(url);
    }
    return { action: "deny" };
  });

  mainWindow.on("close", (event) => {
    if (!isQuitting && tray) {
      event.preventDefault();
      mainWindow.hide();
    }
  });

  const startUrl = DEV_URL || `${APP_ORIGIN}/`;
  void mainWindow.loadURL(startUrl);
}

app.whenReady().then(async () => {
  await ensurePythonDaemon();
  registerAppProtocol();
  registerIpcHandlers();
  createMainWindow();
  createTray();

  app.on("activate", () => {
    if (mainWindow && !mainWindow.isDestroyed()) {
      mainWindow.show();
      mainWindow.focus();
    }
  });
});

app.on("before-quit", async (event) => {
  if (isQuitting && !tabsManager && !spawnedDaemon) {
    return;
  }
  event.preventDefault();
  isQuitting = true;
  if (tabsManager) {
    const mgr = tabsManager;
    tabsManager = null;
    try {
      await mgr.closeAll();
    } catch {
      // ignore
    }
  }
  await shutdownSpawnedDaemon();
  app.exit(0);
});

app.on("window-all-closed", () => {
  if (process.platform !== "darwin") {
    app.quit();
  }
});
