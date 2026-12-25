export interface DaemonConnectionInfo {
  host: string;
  port: number;
  token: string;
}

export interface EmbeddedBrowserTab {
  account_id: string;
  platform: string;
  display_name: string;
  url: string;
  title: string;
  loading: boolean;
  canGoBack: boolean;
  canGoForward: boolean;
  opened_at: string;
}

export interface EmbeddedBrowserState {
  tabs: EmbeddedBrowserTab[];
  activeAccountId: string | null;
}

export interface EmbeddedBrowserOpenResult {
  ok: boolean;
  already_open: boolean;
  account_id: string;
  platform: string;
  display_name: string;
  url: string;
  message: string;
}

export interface DesktopBridge {
  runtime: "electron";
  platform: string;
  getDaemonConnection: () => Promise<DaemonConnectionInfo>;
  keychainSupported: () => Promise<boolean>;
  keychainSet: (account: string, secret: string) => Promise<void>;
  keychainGet: (account: string) => Promise<string>;
  keychainDelete: (account: string) => Promise<void>;
  quitApp: () => Promise<void>;
  openExternalUrl: (url: string) => Promise<{ ok: boolean }>;
  getPathForFile: (file: File) => string;
  browserTabs: {
    open: (accountId: string, url?: string) => Promise<EmbeddedBrowserOpenResult>;
    list: () => Promise<EmbeddedBrowserState>;
    activate: (accountId: string) => Promise<EmbeddedBrowserState>;
    hideAll: () => Promise<EmbeddedBrowserState>;
    reload: (accountId: string) => Promise<{ ok: boolean }>;
    goBack: (accountId: string) => Promise<{ ok: boolean }>;
    goForward: (accountId: string) => Promise<{ ok: boolean }>;
    syncSession: (accountId: string) => Promise<{
      ok: boolean;
      supported?: boolean;
      rejected_reason?: string;
      message?: string;
      stats?: { added: number; updated: number; removed: number; kept: number; total: number };
    }>;
    close: (accountId: string) => Promise<{
      ok: boolean;
      closed: boolean;
      already_closed?: boolean;
      account_id?: string;
      message: string;
    }>;
    closeAll: () => Promise<{ ok: boolean; closed_count: number; message: string }>;
    setBounds: (rect: { x: number; y: number; width: number; height: number }) => Promise<{ ok: boolean }>;
    setOverlayHidden: (hidden: boolean) => Promise<{ ok: boolean }>;
    onUpdate: (callback: (state: EmbeddedBrowserState) => void) => () => void;
  };
}

declare global {
  interface Window {
    sadouDesktop?: DesktopBridge;
  }
}

export function getDesktopBridge(): DesktopBridge | null {
  if (typeof window === "undefined") return null;
  const bridge = window.sadouDesktop;
  return bridge && bridge.runtime === "electron" ? bridge : null;
}

export function isElectronRuntime(): boolean {
  return getDesktopBridge() !== null;
}

export function isTauriNativeRuntime(): boolean {
  return typeof window !== "undefined" && "__TAURI_INTERNALS__" in window;
}

export function isDesktopRuntime(): boolean {
  return isElectronRuntime() || isTauriNativeRuntime();
}
