import type { BrandLogoMood } from "@/assets/brandMark";

export type DesktopRuntimeKind = "tauri" | "web";

export interface DaemonConnectionInfo {
  host: string;
  port: number;
  token: string;
}

export interface DesktopCapabilities {
  nativeFilePath: boolean;
  keychain: boolean;
  tray: boolean;
  nativeDragDropPaths: boolean;
}

export interface DesktopHost {
  runtime: DesktopRuntimeKind;
  capabilities: DesktopCapabilities;
  getDaemonConnection: () => Promise<DaemonConnectionInfo>;
  keychainSupported: () => Promise<boolean>;
  keychainSet: (account: string, secret: string) => Promise<void>;
  keychainGet: (account: string) => Promise<string>;
  keychainDelete: (account: string) => Promise<void>;
  setBrandMood: (mood: BrandLogoMood) => Promise<void>;
  quitApp: () => Promise<void>;
  openExternalUrl: (url: string) => Promise<{ ok: boolean }>;
  getPathForFile: (file: File) => string;
}
