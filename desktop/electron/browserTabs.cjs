"use strict";

const crypto = require("node:crypto");
const { WebContentsView, session } = require("electron");

const ALLOWED_SCHEMES = new Set(["http:", "https:", "ws:", "wss:", "blob:", "data:"]);
const ALLOWED_PERMISSIONS = new Set(["fullscreen", "clipboard-sanitized-write"]);

function isLoopbackHost(rawHost) {
  const host = String(rawHost || "").trim().toLowerCase().replace(/^\[|\]$/g, "");
  if (!host) return false;
  return (
    host === "localhost" ||
    host.endsWith(".localhost") ||
    host === "127.0.0.1" ||
    host.startsWith("127.") ||
    host === "::1" ||
    host === "0.0.0.0" ||
    host === "0:0:0:0:0:0:0:1"
  );
}

function isAllowedRemoteUrl(rawUrl) {
  try {
    const parsed = new URL(String(rawUrl || ""));
    if (!ALLOWED_SCHEMES.has(parsed.protocol.toLowerCase())) {
      return false;
    }
    if (parsed.protocol === "blob:" || parsed.protocol === "data:") {
      return true;
    }
    return !isLoopbackHost(parsed.hostname);
  } catch {
    return false;
  }
}

function isAllowedNavigationUrl(rawUrl) {
  try {
    const parsed = new URL(String(rawUrl || ""));
    if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
      return false;
    }
    return !isLoopbackHost(parsed.hostname);
  } catch {
    return false;
  }
}

function buildCleanChromeUserAgent() {
  const rawChrome = String(process.versions.chrome || "136.0.0.0");
  const major = rawChrome.split(".")[0] || "136";
  let osToken = "X11; Linux x86_64";
  if (process.platform === "darwin") {
    osToken = "Macintosh; Intel Mac OS X 10_15_7";
  } else if (process.platform === "win32") {
    osToken = "Windows NT 10.0; Win64; x64";
  }
  return `Mozilla/5.0 (${osToken}) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/${major}.0.0.0 Safari/537.36`;
}

function parseProxyUrl(rawProxy) {
  const text = String(rawProxy || "").trim();
  if (!text) return null;
  try {
    const parsed = new URL(text);
    if (!parsed.hostname) return null;
    const scheme = parsed.protocol.replace(":", "").toLowerCase();
    const port = parsed.port ? `:${parsed.port}` : "";
    const hostPort = `${parsed.hostname}${port}`;
    const proxyRules = `${scheme}=${hostPort}`;
    return {
      proxyRules,
      hostname: parsed.hostname.toLowerCase(),
      port: parsed.port ? Number(parsed.port) : null,
      username: parsed.username ? decodeURIComponent(parsed.username) : "",
      password: parsed.password ? decodeURIComponent(parsed.password) : "",
    };
  } catch {
    return null;
  }
}

function mapSameSite(raw) {
  const low = String(raw || "").trim().toLowerCase();
  if (low === "strict") return "strict";
  if (low === "lax") return "lax";
  if (low === "none" || low === "no_restriction") return "no_restriction";
  return undefined;
}

function canonicalCookieKey(name, domain, cookiePath = "/") {
  const cleanName = String(name || "").trim();
  const cleanDomain = String(domain || "").trim().toLowerCase();
  const cleanPath = String(cookiePath || "/").trim() || "/";
  return `${cleanName}\0${cleanDomain}\0${cleanPath}`;
}

function toElectronCookie(cookie) {
  if (!cookie || typeof cookie !== "object") return null;
  const name = String(cookie.name || "").trim();
  const domain = String(cookie.domain || "").trim();
  if (!name || !domain) return null;
  const cleanHost = domain.startsWith(".") ? domain.slice(1) : domain;
  if (!cleanHost || isLoopbackHost(cleanHost)) return null;
  const isHostPrefixed = name.startsWith("__Host-");
  const isSecurePrefixed = name.startsWith("__Secure-");
  const cookiePath = isHostPrefixed ? "/" : String(cookie.path || "/").trim() || "/";
  const sameSite = mapSameSite(cookie.sameSite);
  let secure = Boolean(cookie.secure);
  if (sameSite === "no_restriction" || isHostPrefixed || isSecurePrefixed) {
    secure = true;
  }
  const url = `${secure ? "https://" : "http://"}${cleanHost}${cookiePath.startsWith("/") ? cookiePath : `/${cookiePath}`}`;
  const details = {
    url,
    name,
    value: String(cookie.value ?? ""),
    path: cookiePath,
    secure,
    httpOnly: Boolean(cookie.httpOnly),
  };
  if (!isHostPrefixed && domain.startsWith(".")) {
    details.domain = domain;
  }
  if (sameSite) {
    details.sameSite = sameSite;
  }
  if (typeof cookie.expires === "number" && Number.isFinite(cookie.expires) && cookie.expires > 0) {
    details.expirationDate = cookie.expires;
  }
  return details;
}

function withTimeout(promise, timeoutMs, label) {
  let timer = null;
  const timeoutPromise = new Promise((_resolve, reject) => {
    timer = setTimeout(() => reject(new Error(`${label}超时`)), timeoutMs);
  });
  return Promise.race([promise, timeoutPromise]).finally(() => {
    if (timer) clearTimeout(timer);
  });
}

function clampRect(rect) {
  if (!rect || typeof rect !== "object") {
    return { x: 0, y: 0, width: 0, height: 0 };
  }
  return {
    x: Math.max(0, Math.round(Number(rect.x) || 0)),
    y: Math.max(0, Math.round(Number(rect.y) || 0)),
    width: Math.max(0, Math.round(Number(rect.width) || 0)),
    height: Math.max(0, Math.round(Number(rect.height) || 0)),
  };
}

class EmbeddedBrowserTabsManager {
  constructor({ mainWindow, callDaemon }) {
    this._mainWindow = mainWindow;
    this._callDaemon = callDaemon;
    this._tabs = new Map();
    this._activeAccountId = null;
    this._bounds = { x: 0, y: 0, width: 0, height: 0 };
    this._overlayHidden = false;
    this._cleanUA = buildCleanChromeUserAgent();
  }

  _serializeState() {
    const tabs = [];
    for (const tab of this._tabs.values()) {
      const wc = tab.view.webContents;
      const alive = !wc.isDestroyed();
      const history = alive ? wc.navigationHistory : null;
      tabs.push({
        account_id: tab.accountId,
        platform: tab.platform,
        display_name: tab.displayName,
        url: alive ? wc.getURL() || tab.initialUrl : tab.initialUrl,
        title: tab.title || tab.displayName,
        loading: alive ? wc.isLoading() : false,
        canGoBack: history ? history.canGoBack() : false,
        canGoForward: history ? history.canGoForward() : false,
        opened_at: tab.openedAt,
      });
    }
    return {
      tabs,
      activeAccountId: this._activeAccountId,
    };
  }

  _broadcast() {
    if (!this._mainWindow || this._mainWindow.isDestroyed()) return;
    const wc = this._mainWindow.webContents;
    if (!wc || wc.isDestroyed()) return;
    wc.send("browser-tabs:updated", this._serializeState());
  }

  _applyVisibility() {
    if (!this._mainWindow || this._mainWindow.isDestroyed()) return;
    const contentView = this._mainWindow.contentView;
    const activeTab =
      this._activeAccountId && !this._overlayHidden
        ? this._tabs.get(this._activeAccountId) || null
        : null;

    for (const tab of this._tabs.values()) {
      const shouldAttach = tab === activeTab && this._bounds.width > 0 && this._bounds.height > 0;
      const isAttached = contentView.children.includes(tab.view);
      if (shouldAttach) {
        if (!isAttached) {
          contentView.addChildView(tab.view);
        }
        tab.view.setVisible(true);
        tab.view.setBounds(this._bounds);
      } else {
        tab.view.setVisible(false);
        tab.view.setBounds({ x: 0, y: 0, width: 0, height: 0 });
        if (isAttached) {
          contentView.removeChildView(tab.view);
        }
      }
    }
  }

  list() {
    return this._serializeState();
  }

  setBounds(rect) {
    this._bounds = clampRect(rect);
    this._applyVisibility();
    return { ok: true, bounds: this._bounds };
  }

  setOverlayHidden(hidden) {
    this._overlayHidden = Boolean(hidden);
    this._applyVisibility();
    return { ok: true, overlayHidden: this._overlayHidden };
  }

  hideAll() {
    this._activeAccountId = null;
    this._applyVisibility();
    this._broadcast();
    return this._serializeState();
  }

  activate(accountId) {
    const id = String(accountId || "").trim();
    if (!this._tabs.has(id)) {
      throw new Error("该账号当前未在软件内打开标签页");
    }
    this._activeAccountId = id;
    this._applyVisibility();
    this._broadcast();
    return this._serializeState();
  }

  async open(accountId, customUrl) {
    const id = String(accountId || "").trim();
    if (!id) throw new Error("account_id 不能为空");

    const existing = this._tabs.get(id);
    if (existing) {
      if (customUrl && isAllowedNavigationUrl(customUrl)) {
        void existing.view.webContents.loadURL(String(customUrl).trim());
      }
      this._activeAccountId = id;
      this._applyVisibility();
      this._broadcast();
      return {
        ok: true,
        already_open: true,
        account_id: existing.accountId,
        platform: existing.platform,
        display_name: existing.displayName,
        url: existing.view.webContents.getURL() || existing.initialUrl,
        message: `已切换到「${existing.displayName}」软件内后台标签`,
      };
    }

    const bootstrap = await this._callDaemon(
      "POST",
      `/api/v1/accounts/${encodeURIComponent(id)}/embedded-browser/acquire`,
      customUrl ? { url: customUrl } : {},
    );
    const targetUrl = String(bootstrap.url || "").trim();
    if (!isAllowedNavigationUrl(targetUrl)) {
      await this._callDaemon(
        "POST",
        `/api/v1/accounts/${encodeURIComponent(id)}/embedded-browser/release`,
        { lease_id: bootstrap.lease_id },
      ).catch(() => {});
      throw new Error("拒绝在软件内打开非公网 http/https 页面地址");
    }

    // Ephemeral in-memory isolated partition (no "persist:" prefix -> zero disk cookie residue).
    const partition = `sadou-tab-${id}-${crypto.randomUUID()}`;
    const tabSession = session.fromPartition(partition, { cache: true });
    tabSession.setUserAgent(this._cleanUA);

    // 1. Strict SSRF & loopback firewall blocking access to local daemon & internal schemes.
    tabSession.webRequest.onBeforeRequest((details, callback) => {
      if (!isAllowedRemoteUrl(details.url)) {
        callback({ cancel: true });
        return;
      }
      callback({ cancel: false });
    });

    // 2. Strict permission lockdown.
    tabSession.setPermissionRequestHandler((_wc, permission, callback) => {
      callback(ALLOWED_PERMISSIONS.has(permission));
    });
    tabSession.setPermissionCheckHandler((_wc, permission) => ALLOWED_PERMISSIONS.has(permission));

    // 3. Per-account proxy (if configured).
    const proxyInfo = parseProxyUrl(bootstrap.proxy_url);
    if (proxyInfo) {
      await tabSession.setProxy({ proxyRules: proxyInfo.proxyRules });
    }

    // 4. Inject cookies strictly inside main process (never exposed to renderer JS).
    const cookies = Array.isArray(bootstrap.cookies) ? bootstrap.cookies : [];
    const injectedKeys = new Set();
    for (const rawCookie of cookies) {
      const details = toElectronCookie(rawCookie);
      if (!details) continue;
      try {
        await tabSession.cookies.set(details);
        const origDomain = String(rawCookie.domain || "").trim().toLowerCase();
        const canonicalDomain = details.domain
          ? details.domain.toLowerCase()
          : origDomain.replace(/^\.+/, "");
        if (canonicalDomain) {
          injectedKeys.add(canonicalCookieKey(details.name, canonicalDomain, details.path));
        }
      } catch {
        // Ignore individual incompatible cookie attributes without aborting session launch.
      }
    }

    // 5. Hardened WebContentsView (no preload, no node, sandboxed, context isolated).
    const view = new WebContentsView({
      webPreferences: {
        preload: undefined,
        nodeIntegration: false,
        contextIsolation: true,
        sandbox: true,
        webSecurity: true,
        allowRunningInsecureContent: false,
        experimentalFeatures: false,
        session: tabSession,
      },
    });
    view.setBackgroundColor("#ffffff");

    const wc = view.webContents;
    wc.setUserAgent(this._cleanUA);

    // Proxy auth scoped strictly to this tab's configured proxy endpoint.
    if (proxyInfo && (proxyInfo.username || proxyInfo.password)) {
      wc.on("login", (event, _request, authInfo, callback) => {
        if (!authInfo.isProxy) {
          return;
        }
        const hostMatches = String(authInfo.host || "").toLowerCase() === proxyInfo.hostname;
        const portMatches = proxyInfo.port === null || Number(authInfo.port) === proxyInfo.port;
        if (hostMatches && portMatches) {
          event.preventDefault();
          callback(proxyInfo.username, proxyInfo.password);
        }
      });
    }

    // Block dangerous navigations & popup windows (reuse current tab for safe http/https links).
    wc.on("will-navigate", (event, url) => {
      if (!isAllowedNavigationUrl(url)) {
        event.preventDefault();
      }
    });
    wc.setWindowOpenHandler(({ url }) => {
      if (isAllowedNavigationUrl(url)) {
        void wc.loadURL(url);
      }
      return { action: "deny" };
    });

    // 6. Seed localStorage per origin strictly inside main process via JSON serialization.
    const originsMap =
      bootstrap.origins && typeof bootstrap.origins === "object" ? bootstrap.origins : {};
    const seededOrigins = new Set();
    let didReloadForLocalStorage = false;

    const tab = {
      accountId: id,
      platform: String(bootstrap.platform || "").trim().toLowerCase(),
      displayName: String(bootstrap.display_name || id).trim(),
      initialUrl: targetUrl,
      title: String(bootstrap.display_name || id).trim(),
      openedAt: new Date().toISOString(),
      leaseId: bootstrap.lease_id || null,
      injectedKeys,
      view,
      tabSession,
    };

    wc.on("did-navigate", async (_event, navUrl) => {
      this._broadcast();
      let origin = "";
      try {
        origin = new URL(navUrl).origin;
      } catch {
        return;
      }
      const pairs = originsMap[origin];
      if (!Array.isArray(pairs) || pairs.length === 0 || seededOrigins.has(origin)) {
        return;
      }
      seededOrigins.add(origin);
      const payloadJson = JSON.stringify(pairs);
      const js = `(() => {
        try {
          const items = ${payloadJson};
          let added = 0;
          for (const pair of items) {
            if (!Array.isArray(pair) || pair.length !== 2) continue;
            const [k, v] = pair;
            if (window.localStorage.getItem(k) === null) {
              window.localStorage.setItem(k, v);
              added += 1;
            }
          }
          return added;
        } catch {
          return 0;
        }
      })()`;
      try {
        const addedCount = await wc.executeJavaScript(js, false);
        if (addedCount > 0 && !didReloadForLocalStorage && !wc.isDestroyed()) {
          didReloadForLocalStorage = true;
          wc.reload();
        }
      } catch {
        // Ignore transient navigation execution errors.
      }
    });

    wc.on("did-navigate-in-page", () => this._broadcast());
    wc.on("did-start-loading", () => this._broadcast());
    wc.on("did-stop-loading", () => this._broadcast());
    wc.on("page-title-updated", (_event, nextTitle) => {
      if (nextTitle) {
        tab.title = String(nextTitle).slice(0, 80);
      }
      this._broadcast();
    });

    this._tabs.set(id, tab);
    this._activeAccountId = id;
    this._applyVisibility();
    this._broadcast();

    void wc.loadURL(targetUrl).catch(() => {});

    return {
      ok: true,
      already_open: false,
      account_id: tab.accountId,
      platform: tab.platform,
      display_name: tab.displayName,
      url: targetUrl,
      message: `已在软件内打开「${tab.displayName}」隔离后台标签`,
    };
  }

  reload(accountId) {
    const tab = this._tabs.get(String(accountId || "").trim());
    if (!tab || tab.view.webContents.isDestroyed()) {
      throw new Error("该标签页未打开");
    }
    tab.view.webContents.reload();
    return { ok: true };
  }

  goBack(accountId) {
    const tab = this._tabs.get(String(accountId || "").trim());
    if (!tab || tab.view.webContents.isDestroyed()) {
      throw new Error("该标签页未打开");
    }
    const history = tab.view.webContents.navigationHistory;
    if (history.canGoBack()) {
      history.goBack();
    }
    return { ok: true };
  }

  goForward(accountId) {
    const tab = this._tabs.get(String(accountId || "").trim());
    if (!tab || tab.view.webContents.isDestroyed()) {
      throw new Error("该标签页未打开");
    }
    const history = tab.view.webContents.navigationHistory;
    if (history.canGoForward()) {
      history.goForward();
    }
    return { ok: true };
  }

  async _destroyTabResources(tab) {
    if (this._mainWindow && !this._mainWindow.isDestroyed()) {
      const contentView = this._mainWindow.contentView;
      if (contentView.children.includes(tab.view)) {
        contentView.removeChildView(tab.view);
      }
    }
    try {
      await tab.tabSession.clearStorageData();
    } catch {
      // ignore
    }
    try {
      if (!tab.view.webContents.isDestroyed()) {
        tab.view.webContents.close();
      }
    } catch {
      // ignore
    }
    await this._callDaemon(
      "POST",
      `/api/v1/accounts/${encodeURIComponent(tab.accountId)}/embedded-browser/release`,
      { lease_id: tab.leaseId || undefined },
    ).catch(() => {});
  }

  async syncSession(accountId, { timeoutMs = 4000 } = {}) {
    const id = String(accountId || "").trim();
    const tab = this._tabs.get(id);
    if (!tab) {
      return { ok: false, supported: false, message: "该账号当前未打开软件内标签页" };
    }
    if (tab.platform === "bilibili" || tab.platform === "x") {
      return {
        ok: false,
        supported: false,
        rejected_reason: "unsupported_platform",
        message: "该平台使用专用接口凭据，暂不支持从内嵌浏览器回写登录态",
      };
    }

    const doSync = async () => {
      const rawCookies = await tab.tabSession.cookies.get({});
      const origins = {};
      const wc = tab.view.webContents;
      if (wc && !wc.isDestroyed()) {
        let curOrigin = "";
        try {
          const parsed = new URL(wc.getURL() || "");
          if (parsed.protocol === "http:" || parsed.protocol === "https:") {
            curOrigin = parsed.origin;
          }
        } catch {
          curOrigin = "";
        }
        if (curOrigin) {
          try {
            const pairs = await wc.executeJavaScript(
              `(() => {
                try {
                  const out = [];
                  for (let i = 0; i < window.localStorage.length && out.length < 200; i++) {
                    const k = window.localStorage.key(i);
                    if (typeof k !== "string") continue;
                    const v = window.localStorage.getItem(k);
                    if (typeof v === "string" && v.length <= 32768) out.push([k, v]);
                  }
                  return out;
                } catch {
                  return [];
                }
              })()`,
              false,
            );
            if (Array.isArray(pairs) && pairs.length > 0) {
              origins[curOrigin] = pairs;
            }
          } catch {
            // Best-effort localStorage read; cookie sync still proceeds.
          }
        }
      }

      const res = await this._callDaemon(
        "POST",
        `/api/v1/accounts/${encodeURIComponent(id)}/embedded-browser/sync-session`,
        {
          lease_id: tab.leaseId || undefined,
          base_injected_keys: Array.from(tab.injectedKeys || []),
          cookies: Array.isArray(rawCookies) ? rawCookies : [],
          origins,
        },
      );
      if (res && res.ok && Array.isArray(res.synced_keys)) {
        tab.injectedKeys = new Set(res.synced_keys);
      }
      return res;
    };

    return withTimeout(doSync(), timeoutMs, "同步登录态");
  }

  async close(accountId) {
    const id = String(accountId || "").trim();
    const tab = this._tabs.get(id);
    if (!tab) {
      return { ok: true, closed: true, already_closed: true, message: "标签页已关闭" };
    }
    try {
      await this.syncSession(id, { timeoutMs: 2500 });
    } catch {
      // Never block closing a tab if session sync times out or platform is unsupported.
    }
    this._tabs.delete(id);
    if (this._activeAccountId === id) {
      const remaining = Array.from(this._tabs.keys());
      this._activeAccountId = remaining.length > 0 ? remaining[remaining.length - 1] : null;
    }
    await this._destroyTabResources(tab);
    this._applyVisibility();
    this._broadcast();
    return {
      ok: true,
      closed: true,
      already_closed: false,
      account_id: id,
      message: `已关闭「${tab.displayName}」后台标签并释放账号锁`,
    };
  }

  async closeAll() {
    const entries = Array.from(this._tabs.values());
    await Promise.allSettled(
      entries.map((tab) => this.syncSession(tab.accountId, { timeoutMs: 1500 })),
    );
    this._tabs.clear();
    this._activeAccountId = null;
    for (const tab of entries) {
      await this._destroyTabResources(tab);
    }
    await this._callDaemon("POST", "/api/v1/accounts/embedded-browser/release-all", {}).catch(
      () => {},
    );
    this._applyVisibility();
    this._broadcast();
    return {
      ok: true,
      closed_count: entries.length,
      message:
        entries.length > 0
          ? `已关闭 ${entries.length} 个软件内后台标签并释放账号锁`
          : "当前没有已打开的软件内标签",
    };
  }
}

module.exports = {
  EmbeddedBrowserTabsManager,
  canonicalCookieKey,
  isLoopbackHost,
  isAllowedRemoteUrl,
  isAllowedNavigationUrl,
  toElectronCookie,
};
