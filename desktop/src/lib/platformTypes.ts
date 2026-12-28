import {
  isPlatformSelectable,
  PLATFORM_CATALOG,
  type ContentType,
  type PlatformPolicyItem,
} from "@/lib/api";

export const CONTENT_TYPES: ContentType[] = ["video", "image_note", "article", "audio"];

/** Every platform with what it can post in this app right now. An unusable one can post nothing. */
export function describePlatforms(policies?: Record<string, PlatformPolicyItem>) {
  return PLATFORM_CATALOG.map((entry) => {
    const pol = policies?.[entry.key];
    const usable =
      isPlatformSelectable(entry.key, policies) && (pol?.engine_supported ?? entry.engineSupported ?? true);
    const types = pol?.supported_content_types ?? entry.supportedContentTypes;
    return { entry, pol, usable, types, canPost: (type: ContentType) => usable && types.includes(type) };
  });
}
