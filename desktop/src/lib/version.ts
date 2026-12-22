export type VersionStage = "alpha" | "beta" | "rc" | "stable";

export interface VersionStageInfo {
  stage: VersionStage;
  shortLabel: string;
  fullLabel: string;
  isPrerelease: boolean;
}

export function getVersionStage(version?: string | null): VersionStageInfo {
  const normalized = (version ?? "").trim().toLowerCase();
  if (/-alpha(?:[.-]|$)/.test(normalized)) {
    return {
      stage: "alpha",
      shortLabel: "Alpha",
      fullLabel: "Alpha 预览版",
      isPrerelease: true,
    };
  }
  if (/-beta(?:[.-]|$)/.test(normalized)) {
    return {
      stage: "beta",
      shortLabel: "Beta",
      fullLabel: "Beta 测试版",
      isPrerelease: true,
    };
  }
  if (/-rc(?:[.-]|$)/.test(normalized)) {
    return {
      stage: "rc",
      shortLabel: "RC",
      fullLabel: "RC 候选版",
      isPrerelease: true,
    };
  }
  return {
    stage: "stable",
    shortLabel: "",
    fullLabel: "",
    isPrerelease: false,
  };
}
