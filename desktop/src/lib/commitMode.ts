import { PLATFORM_LABELS, type ContentType, type PlatformPolicyItem } from "@/lib/api/types";

/** 最后一步由谁点：manual = 软件填好，用户点发布；auto = 软件自己点。 */
export type CommitMode = "manual" | "auto";

/** 只能手动发布的平台（公众号点「发表」后不能撤回，并且会占用群发次数）。 */
export const MANUAL_ONLY_PLATFORMS = ["wechat"];

const STORAGE_KEY = "sadou_commit_mode_v1";

export function normalizeCommitMode(value: unknown): CommitMode {
  return value === "auto" ? "auto" : "manual";
}

export function readCommitMode(): CommitMode {
  try {
    return normalizeCommitMode(localStorage.getItem(STORAGE_KEY));
  } catch {
    return "manual";
  }
}

export function saveCommitMode(mode: CommitMode): void {
  try {
    localStorage.setItem(STORAGE_KEY, mode);
  } catch {
    // ignore
  }
}

export function effectiveCommitMode(mode: CommitMode, platform: string): CommitMode {
  return MANUAL_ONLY_PLATFORMS.includes(platform) ? "manual" : mode;
}

/** 平台自己能不能到点发布；不能的要由这台电脑到点再填。 */
export function schedulesOnPlatform(policy: PlatformPolicyItem | undefined, contentType: ContentType): boolean {
  if (!policy?.supports_platform_schedule) return false;
  return policy.scheduled_content_types?.includes(contentType) ?? true;
}

const names = (platforms: string[]) => platforms.map((p) => PLATFORM_LABELS[p] ?? p).join("、");

/** 说明当前选择会发生什么。localPlatforms 是不能在平台上定时的平台。 */
export function commitModeHints(
  mode: CommitMode,
  options: { scheduled?: boolean; platforms?: string[]; localPlatforms?: string[] } = {},
): string[] {
  const { scheduled = false, platforms = [], localPlatforms = [] } = options;
  const forced = platforms.filter((p) => MANUAL_ONLY_PLATFORMS.includes(p));
  if (mode === "auto") {
    return [
      "软件会自己点发布，更省时间。有的平台不允许这样做，账号被限制的风险更高。",
      ...(forced.length > 0 ? [`${names(forced)}只能手动发布，填好后会提醒你。`] : []),
    ];
  }
  if (!scheduled) return ["软件会打开窗口填好内容，你看过再点发布。"];
  const onPlatform = platforms.length === 0 || platforms.some((p) => !localPlatforms.includes(p));
  return [
    ...(onPlatform
      ? ["软件会填好内容和时间，你点一下发布，平台到点自动发出。点完就可以关电脑。"]
      : []),
    ...(localPlatforms.length > 0
      ? [`${names(localPlatforms)}要到点才能填，到时会提醒你回来点发布，电脑和软件要开着。`]
      : []),
  ];
}
