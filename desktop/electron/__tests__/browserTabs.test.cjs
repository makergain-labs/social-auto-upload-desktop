"use strict";

const assert = require("node:assert/strict");
const Module = require("node:module");
const test = require("node:test");

// Stub the electron module so browserTabs.cjs can be unit-tested in plain Node.
const originalLoad = Module._load;
Module._load = function patchedLoad(request, parent, isMain) {
  if (request === "electron") {
    return {
      WebContentsView: class FakeWebContentsView {},
      session: { fromPartition: () => ({}) },
    };
  }
  return originalLoad.call(this, request, parent, isMain);
};

const {
  EmbeddedBrowserTabsManager,
  canonicalCookieKey,
  toElectronCookie,
} = require("../browserTabs.cjs");

Module._load = originalLoad;

test("toElectronCookie enforces __Host-, __Secure-, sameSite, and hostOnly", () => {
  const hostCookie = toElectronCookie({
    name: "__Host-sid",
    value: "abc",
    domain: ".douyin.com",
    path: "/nested",
    secure: false,
    sameSite: "lax",
  });
  assert.equal(hostCookie.domain, undefined);
  assert.equal(hostCookie.path, "/");
  assert.equal(hostCookie.secure, true);
  assert.equal(hostCookie.url, "https://douyin.com/");

  const domainCookie = toElectronCookie({
    name: "uid",
    value: "123",
    domain: ".douyin.com",
    path: "/",
    secure: false,
    sameSite: "none",
  });
  assert.equal(domainCookie.domain, ".douyin.com");
  assert.equal(domainCookie.secure, true);
  assert.equal(domainCookie.sameSite, "no_restriction");

  const plainHost = toElectronCookie({
    name: "lang",
    value: "zh",
    domain: "creator.douyin.com",
    path: "/",
    secure: true,
  });
  assert.equal(plainHost.domain, undefined);
  assert.equal(plainHost.url, "https://creator.douyin.com/");
});

test("EmbeddedBrowserTabsManager.syncSession builds payload, updates injectedKeys, and skips bilibili/x", async () => {
  const calls = [];
  const mgr = new EmbeddedBrowserTabsManager({
    mainWindow: { isDestroyed: () => true },
    callDaemon: async (method, path, body) => {
      calls.push({ method, path, body });
      return {
        ok: true,
        supported: true,
        synced_keys: [canonicalCookieKey("sid", ".douyin.com", "/")],
      };
    },
  });

  mgr._tabs.set("acc_bili", {
    accountId: "acc_bili",
    platform: "bilibili",
    leaseId: "l_bili",
    injectedKeys: new Set(),
    tabSession: { cookies: { get: async () => [] } },
    view: { webContents: { isDestroyed: () => true } },
  });
  const biliRes = await mgr.syncSession("acc_bili");
  assert.equal(biliRes.ok, false);
  assert.equal(biliRes.supported, false);
  assert.equal(calls.length, 0);

  mgr._tabs.set("acc_dy", {
    accountId: "acc_dy",
    platform: "douyin",
    leaseId: "l_dy",
    injectedKeys: new Set([canonicalCookieKey("old", ".douyin.com", "/")]),
    tabSession: {
      cookies: {
        get: async () => [{ name: "sid", value: "new", domain: ".douyin.com", hostOnly: false, path: "/" }],
      },
    },
    view: {
      webContents: {
        isDestroyed: () => false,
        getURL: () => "https://creator.douyin.com/creator-micro/home",
        executeJavaScript: async () => [["token_k", "token_v"]],
      },
    },
  });

  const dyRes = await mgr.syncSession("acc_dy");
  assert.equal(dyRes.ok, true);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].method, "POST");
  assert.equal(calls[0].path, "/api/v1/accounts/acc_dy/embedded-browser/sync-session");
  assert.equal(calls[0].body.lease_id, "l_dy");
  assert.deepEqual(calls[0].body.base_injected_keys, [canonicalCookieKey("old", ".douyin.com", "/")]);
  assert.deepEqual(calls[0].body.origins, {
    "https://creator.douyin.com": [["token_k", "token_v"]],
  });
  assert.deepEqual(Array.from(mgr._tabs.get("acc_dy").injectedKeys), [
    canonicalCookieKey("sid", ".douyin.com", "/"),
  ]);
});

test("EmbeddedBrowserTabsManager.syncSession enforces timeout", async () => {
  const mgr = new EmbeddedBrowserTabsManager({
    mainWindow: { isDestroyed: () => true },
    callDaemon: async () => ({ ok: true }),
  });
  mgr._tabs.set("acc_slow", {
    accountId: "acc_slow",
    platform: "douyin",
    leaseId: "l_slow",
    injectedKeys: new Set(),
    tabSession: {
      cookies: {
        get: () => new Promise(() => {}),
      },
    },
    view: { webContents: { isDestroyed: () => true } },
  });
  await assert.rejects(() => mgr.syncSession("acc_slow", { timeoutMs: 50 }), /超时/);
});
