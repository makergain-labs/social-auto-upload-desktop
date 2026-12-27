import type { DesktopHost } from "./types";

/** Web preview fallback host (no native daemon bridge). */
export function createWebHost(): DesktopHost {
  return {
    runtime: "web",
    capabilities: {
      nativeFilePath: false,
      keychain: false,
      tray: false,
      nativeDragDropPaths: false,
    },
    getDaemonConnection: async () => {
      throw new Error("Web 预览模式未连接到桌面宿主");
    },
    keychainSupported: async () => false,
    keychainSet: async () => {
      throw new Error("Web 预览模式不支持系统凭据库");
    },
    keychainGet: async () => {
      throw new Error("Web 预览模式不支持系统凭据库");
    },
    keychainDelete: async () => {},
    setBrandMood: async () => {},
    quitApp: async () => {},
    onCloseAsked: async () => () => {},
    keepInBackground: async () => {},
    autostartEnabled: async () => false,
    setAutostart: async () => {},
    openExternalUrl: async (url) => {
      if (typeof window !== "undefined") {
        window.open(url, "_blank", "noopener,noreferrer");
      }
      return { ok: true };
    },
    getPathForFile: () => "",
  };
}
