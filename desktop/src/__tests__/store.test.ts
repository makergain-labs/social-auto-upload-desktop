import assert from "node:assert/strict";
import test from "node:test";
import { createStore } from "@/lib/store";

test("createStore updates state, notifies listeners, ignores no-ops, and resets", () => {
  const store = createStore({ count: 0, label: "init" });
  const seen: number[] = [];
  const unsubscribe = store.subscribe(() => {
    seen.push(store.getState().count);
  });

  store.setState({ count: 1 });
  store.setState({ count: 1 }); // no-op should not notify
  store.setState((prev) => ({ count: prev.count + 2 }));
  assert.equal(store.getState().count, 3);
  assert.equal(store.getState().label, "init");
  assert.deepEqual(seen, [1, 3]);

  unsubscribe();
  store.setState({ count: 10 });
  assert.deepEqual(seen, [1, 3]);

  store.reset();
  assert.equal(store.getState().count, 0);
  assert.equal(store.getState().label, "init");
});
