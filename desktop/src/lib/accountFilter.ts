import type { Account, AccountGroup } from "@/lib/api";

/** `null` means every platform. */
export type PlatformFilter = string | null;

export const matchesPlatform = (account: Pick<Account, "platform">, platform: PlatformFilter): boolean =>
  platform === null || account.platform === platform;

/** Accounts of a group that are also on the chosen platform; platforms the group skips stay out. */
export function groupAccountsOnPlatform<T extends Pick<Account, "id" | "platform">>(
  accounts: T[],
  group: Pick<AccountGroup, "account_ids" | "excluded_platforms">,
  platform: PlatformFilter,
): T[] {
  return accounts.filter(
    (a) =>
      (group.account_ids ?? []).includes(a.id) &&
      !(group.excluded_platforms ?? []).includes(a.platform) &&
      matchesPlatform(a, platform),
  );
}
