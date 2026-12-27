import { useEffect, useState } from "react";

export type ThemeChoice = "system" | "light" | "dark";
export type TextSize = "auto" | "md" | "lg" | "xl";

export const THEME_CHOICES: Array<{ value: ThemeChoice; label: string }> = [
  { value: "system", label: "跟随系统" },
  { value: "light", label: "浅色" },
  { value: "dark", label: "深色" },
];
export const TEXT_SIZES: Array<{ value: TextSize; label: string; scale: number }> = [
  { value: "auto", label: "标准", scale: 1 },
  { value: "md", label: "大一点", scale: 1.08 },
  { value: "lg", label: "再大点", scale: 1.16 },
  { value: "xl", label: "最大", scale: 1.24 },
];

const THEME_KEY = "sadou_theme_v1";
const TEXT_SIZE_KEY = "sau.uiFontScale";

function read<T extends string>(key: string, allowed: Array<{ value: T }>, fallback: T): T {
  try {
    const raw = localStorage.getItem(key);
    return allowed.find((item) => item.value === raw)?.value ?? fallback;
  } catch {
    return fallback;
  }
}

function save(key: string, value: string) {
  try {
    localStorage.setItem(key, value);
  } catch {
    // Still applies until the app closes.
  }
}

export function stepTextSize(current: TextSize, step: 1 | -1): TextSize {
  const at = TEXT_SIZES.findIndex((item) => item.value === current) + step;
  return TEXT_SIZES[Math.min(TEXT_SIZES.length - 1, Math.max(0, at))].value;
}

/** Colours and text size, both remembered on this computer. */
export function useAppearance() {
  const [theme, setTheme] = useState(() => read(THEME_KEY, THEME_CHOICES, "system"));
  const [textSize, setTextSize] = useState(() => read(TEXT_SIZE_KEY, TEXT_SIZES, "auto"));

  useEffect(() => {
    save(THEME_KEY, theme);
    const system = window.matchMedia("(prefers-color-scheme: dark)");
    const apply = () =>
      document.documentElement.classList.toggle("dark", theme === "dark" || (theme === "system" && system.matches));
    apply();
    system.addEventListener("change", apply);
    return () => system.removeEventListener("change", apply);
  }, [theme]);

  useEffect(() => {
    save(TEXT_SIZE_KEY, textSize);
    const scale = TEXT_SIZES.find((item) => item.value === textSize)?.scale ?? 1;
    document.documentElement.style.setProperty("--ui-font-scale", String(scale));
  }, [textSize]);

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (!(event.metaKey || event.ctrlKey) || event.altKey) return;
      if (event.key === "=" || event.key === "+") setTextSize((size) => stepTextSize(size, 1));
      else if (event.key === "-" || event.key === "_") setTextSize((size) => stepTextSize(size, -1));
      else if (event.key === "0") setTextSize("auto");
      else return;
      event.preventDefault();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);

  return { theme, setTheme, textSize, setTextSize };
}

export type Appearance = ReturnType<typeof useAppearance>;
