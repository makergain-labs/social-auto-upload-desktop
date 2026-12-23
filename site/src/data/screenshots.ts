import type { ImageMetadata } from "astro";

import heroLight from "../assets/_synced/screenshots/hero-dashboard-light.webp";
import heroDark from "../assets/_synced/screenshots/hero-dashboard-dark.webp";
import composerLight from "../assets/_synced/screenshots/composer-light.webp";
import composerDark from "../assets/_synced/screenshots/composer-dark.webp";
import tasksLight from "../assets/_synced/screenshots/tasks-light.webp";
import tasksDark from "../assets/_synced/screenshots/tasks-dark.webp";
import accountsLight from "../assets/_synced/screenshots/accounts-light.webp";
import accountsDark from "../assets/_synced/screenshots/accounts-dark.webp";
import aiConnectLight from "../assets/_synced/screenshots/ai-connect-light.webp";
import aiConnectDark from "../assets/_synced/screenshots/ai-connect-dark.webp";

export type ScreenshotKey = "dashboard" | "composer" | "tasks" | "accounts" | "ai-connect";

export const SCREENSHOT_ASSETS: Record<
  ScreenshotKey,
  { light: ImageMetadata; dark: ImageMetadata; eager?: boolean }
> = {
  dashboard: { light: heroLight, dark: heroDark, eager: true },
  composer: { light: composerLight, dark: composerDark },
  tasks: { light: tasksLight, dark: tasksDark },
  accounts: { light: accountsLight, dark: accountsDark },
  "ai-connect": { light: aiConnectLight, dark: aiConnectDark },
};
