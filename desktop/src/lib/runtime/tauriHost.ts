import type { DaemonConnectionInfo, DesktopHost } from "./types";

/** Primary native desktop runtime adapter for Tauri v2 (uses external system browser). */
export function createTauriHost(): DesktopHost {
  const call = async <T>(cmd: string, args?: Record<string, unknown>): Promise<T> => {
    const { invoke } = await import("@tauri-apps/api/core");
    return invoke<T>(cmd, args);
  };

  return {
    runtime: "tauri",
    capabilities: {
      nativeFilePath: false,
      keychain: true,
      tray: true,
      nativeDragDropPaths: true,
    },
    getDaemonConnection: () => call<DaemonConnectionInfo>("get_daemon_connection"),
    keychainSupported: () => call<boolean>("keychain_supported"),
    keychainSet: (account, secret) => call<void>("keychain_set", { account, secret }),
    keychainGet: (account) => call<string>("keychain_get", { account }),
    keychainDelete: (account) => call<void>("keychain_delete", { account }),
    setBrandMood: (mood) => call<void>("set_brand_mood", { mood }),
    quitApp: () => call<void>("quit_app"),
    onCloseAsked: async (handler) => {
      const { listen } = await import("@tauri-apps/api/event");
      return listen("close-asked", handler);
    },
    keepInBackground: () => call<void>("keep_in_background"),
    autostartEnabled: () => call<boolean>("autostart_enabled"),
    setAutostart: (enabled) => call<void>("set_autostart", { enabled }),
    openExternalUrl: async (url) => {
      await call<void>("open_external_url", { url });
      return { ok: true };
    },
    getPathForFile: (file) => (file as File & { path?: string }).path ?? "",
  };
}
