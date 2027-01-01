import type { LoginImportItem } from "@/lib/api/types";

export const NEW_ACCOUNT = "new";
export const MIN_MOVE_PASSWORD = 8;

/** target 为空表示还没选导入到哪个账号。 */
export interface ImportChoice {
  on: boolean;
  target: string;
}

export interface ImportResult {
  accountId: string | null;
  platform: string;
  name: string;
  ok: boolean;
  message: string;
}

export function initialImportChoices(items: LoginImportItem[]): Record<string, ImportChoice> {
  return Object.fromEntries(
    items.map((item) => {
      const target = item.matched_account_id ?? (item.needs_choice ? "" : NEW_ACCOUNT);
      return [item.platform, { on: item.logged_in === "yes" && target !== "", target }];
    }),
  );
}

/** 没选好账号的不算已选，免得登录写到别的账号里。 */
export function selectedImports(
  items: LoginImportItem[],
  choices: Record<string, ImportChoice>,
): LoginImportItem[] {
  return items.filter((item) => choices[item.platform]?.on && choices[item.platform].target !== "");
}

export function importResultTitle(results: ImportResult[], moved: boolean): string {
  const ok = results.filter((r) => r.ok).length;
  const rest = results.length - ok;
  const head = moved ? "搬家完成" : "导入完成";
  if (results.length === 0) return head;
  if (rest === 0) return `${head}：${ok} 个都能用`;
  return ok === 0 ? `${head}：${rest} 个都要处理` : `${head}：${ok} 个能用，${rest} 个要处理`;
}

export function moveExportProblem(password: string, repeat: string): string | null {
  if (password.length < MIN_MOVE_PASSWORD) return `密码至少要 ${MIN_MOVE_PASSWORD} 位`;
  return password === repeat ? null : "两次输入的密码不一样";
}
