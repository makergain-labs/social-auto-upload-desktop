import { detectRuntimeKind } from "@/lib/runtime";

const UNREAD_KEY = "sadou.unreadHarvest";
const VIEW_MS = 3000;

export function hasUnreadHarvest(): boolean {
  try {
    return localStorage.getItem(UNREAD_KEY) === "1";
  } catch {
    return false;
  }
}

export function saveUnreadHarvest(unread: boolean) {
  try {
    if (unread) localStorage.setItem(UNREAD_KEY, "1");
    else localStorage.removeItem(UNREAD_KEY);
  } catch {
    // The in-memory notice still works when storage is unavailable.
  }
}

// A job finishing is not evidence that anyone is looking at the window.
// Wait for a return or interaction, then allow time to see the gold icon.
export function watchHarvestView(restored: boolean, onViewed: () => void) {
  let timer: number | undefined;
  let disposed = false;
  let unlisten: (() => void) | undefined;
  const native = detectRuntimeKind() === "tauri";
  const cancel = () => {
    window.clearTimeout(timer);
    timer = undefined;
  };
  const start = () => {
    if (disposed || timer !== undefined || document.hidden) return;
    const id = window.setTimeout(async () => {
      if (id !== timer) return;
      let foreground = document.hasFocus();
      if (native) {
        try {
          const { getCurrentWindow } = await import("@tauri-apps/api/window");
          const win = getCurrentWindow();
          const [visible, focused, minimized] = await Promise.all([
            win.isVisible(), win.isFocused(), win.isMinimized(),
          ]);
          foreground = visible && focused && !minimized;
        } catch {
          foreground = document.hasFocus();
        }
      }
      if (id !== timer) return;
      timer = undefined;
      if (foreground && !document.hidden) onViewed();
    }, VIEW_MS);
    timer = id;
  };
  const visibilityChanged = () => {
    if (document.hidden) cancel();
    else if (document.hasFocus()) start();
  };
  const interact = (event: Event) => {
    if (event.isTrusted && document.hasFocus()) start();
  };

  window.addEventListener("focus", start);
  window.addEventListener("blur", cancel);
  document.addEventListener("visibilitychange", visibilityChanged);
  window.addEventListener("pointerdown", interact, true);
  window.addEventListener("keydown", interact, true);
  if (native) {
    // Tray and Dock restores can focus the native window before the webview.
    import("@tauri-apps/api/window")
      .then(({ getCurrentWindow }) =>
        getCurrentWindow().onFocusChanged(({ payload }) => payload ? start() : cancel()),
      )
      .then((off) => {
        if (disposed) off();
        else unlisten = off;
      })
      .catch(() => { /* DOM focus events remain available. */ });
  }
  if (restored) visibilityChanged();

  return () => {
    disposed = true;
    cancel();
    unlisten?.();
    window.removeEventListener("focus", start);
    window.removeEventListener("blur", cancel);
    document.removeEventListener("visibilitychange", visibilityChanged);
    window.removeEventListener("pointerdown", interact, true);
    window.removeEventListener("keydown", interact, true);
  };
}
