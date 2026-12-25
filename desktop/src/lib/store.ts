import { useSyncExternalStore } from "react";

export type StoreListener = () => void;
export type StoreUpdater<T> = Partial<T> | ((prev: T) => Partial<T> | T);

export interface Store<T> {
  getState: () => T;
  setState: (updater: StoreUpdater<T>) => void;
  reset: () => void;
  subscribe: (listener: StoreListener) => () => void;
}

/**
 * Tiny zero-dependency reactive store built on React 19's useSyncExternalStore.
 */
export function createStore<T extends object>(initialState: T): Store<T> {
  let state: T = initialState;
  const listeners = new Set<StoreListener>();

  const notify = () => {
    for (const listener of listeners) {
      listener();
    }
  };

  return {
    getState: () => state,
    setState: (updater) => {
      const partial = typeof updater === "function" ? updater(state) : updater;
      if (partial === state) return;
      const next = { ...state, ...partial };
      if (Object.keys(partial).every((k) => Object.is((state as Record<string, unknown>)[k], (next as Record<string, unknown>)[k]))) {
        return;
      }
      state = next;
      notify();
    },
    reset: () => {
      if (Object.is(state, initialState)) return;
      state = initialState;
      notify();
    },
    subscribe: (listener) => {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
  };
}

export function useStore<T extends object, R>(store: Store<T>, selector: (state: T) => R): R {
  return useSyncExternalStore(
    store.subscribe,
    () => selector(store.getState()),
    () => selector(store.getState()),
  );
}
