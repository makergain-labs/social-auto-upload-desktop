import assert from "node:assert/strict";
import test from "node:test";
import { rushedAccounts } from "@/components/batch/batchTypes";

test("only accounts that get several posts at once count as rushed", () => {
  const rows = (...ids: string[][]) => ids.map((accountIds) => ({ accountIds }));
  assert.deepEqual(rushedAccounts(rows(["a", "b"], ["a"], ["a", "c"])), { accounts: 1, most: 3 });
  assert.deepEqual(rushedAccounts(rows(["a"], ["b"])), { accounts: 0, most: 0 });
  assert.deepEqual(rushedAccounts([]), { accounts: 0, most: 0 });
});
