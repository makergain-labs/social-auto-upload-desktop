"use strict";

const { contextBridge, ipcRenderer, webUtils } = require("electron");

const api = Object.freeze({
  runtime: "electron",
  platform: process.platform,
  getDaemonConnection: () => ipcRenderer.invoke("daemon:get-connection"),
  keychainSupported: () => ipcRenderer.invoke("keychain:supported"),
  keychainSet: (account, secret) => ipcRenderer.invoke("keychain:set", String(account ?? ""), String(secret ?? "")),
  keychainGet: (account) => ipcRenderer.invoke("keychain:get", String(account ?? "")),
  keychainDelete: (account) => ipcRenderer.invoke("keychain:delete", String(account ?? "")),
  quitApp: () => ipcRenderer.invoke("app:quit"),
  openExternalUrl: (url) => ipcRenderer.invoke("app:open-external-url", String(url ?? "")),
  getPathForFile: (file) => {
    try {
      return webUtils.getPathForFile(file) || "";
    } catch {
      return "";
    }
  },
  browserTabs: Object.freeze({
    open: (accountId, url) =>
      ipcRenderer.invoke("browser-tabs:open", String(accountId ?? ""), url ? String(url) : undefined),
    list: () => ipcRenderer.invoke("browser-tabs:list"),
    activate: (accountId) => ipcRenderer.invoke("browser-tabs:activate", String(accountId ?? "")),
    hideAll: () => ipcRenderer.invoke("browser-tabs:hide-all"),
    reload: (accountId) => ipcRenderer.invoke("browser-tabs:reload", String(accountId ?? "")),
    goBack: (accountId) => ipcRenderer.invoke("browser-tabs:go-back", String(accountId ?? "")),
    goForward: (accountId) => ipcRenderer.invoke("browser-tabs:go-forward", String(accountId ?? "")),
    syncSession: (accountId) => ipcRenderer.invoke("browser-tabs:sync-session", String(accountId ?? "")),
    close: (accountId) => ipcRenderer.invoke("browser-tabs:close", String(accountId ?? "")),
    closeAll: () => ipcRenderer.invoke("browser-tabs:close-all"),
    setBounds: (rect) => ipcRenderer.invoke("browser-tabs:set-bounds", rect),
    setOverlayHidden: (hidden) => ipcRenderer.invoke("browser-tabs:set-overlay-hidden", Boolean(hidden)),
    onUpdate: (callback) => {
      if (typeof callback !== "function") return () => {};
      const listener = (_event, state) => {
        callback(state);
      };
      ipcRenderer.on("browser-tabs:updated", listener);
      return () => {
        ipcRenderer.removeListener("browser-tabs:updated", listener);
      };
    },
  }),
});

contextBridge.exposeInMainWorld("sadouDesktop", api);
