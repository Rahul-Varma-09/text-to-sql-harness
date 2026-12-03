/**
 * Light, dark or system appearance, chosen per browser. ``system`` follows the OS; the others
 * set ``data-mode`` on <html>, which src/styles/index.css reads. Stored in localStorage when it
 * is available (private windows may refuse it: the choice then lasts for the page only).
 */
import { useSyncExternalStore } from "react";

export const APPEARANCES = ["light", "dark", "system"] as const;
export type Appearance = (typeof APPEARANCES)[number];

const STORAGE_KEY = "t2s.appearance";
const listeners = new Set<() => void>();
let current: Appearance = read();

function read(): Appearance {
  try {
    const stored = globalThis.localStorage?.getItem(STORAGE_KEY);
    return APPEARANCES.includes(stored as Appearance) ? (stored as Appearance) : "system";
  } catch {
    return "system";
  }
}

/** Puts the choice on <html>; called once before the first render, so nothing flashes. */
export function applyAppearance(appearance: Appearance = current): void {
  const root = globalThis.document?.documentElement;
  if (!root) return;
  if (appearance === "system") delete root.dataset.mode;
  else root.dataset.mode = appearance;
}

export function setAppearance(appearance: Appearance): void {
  current = appearance;
  try {
    globalThis.localStorage?.setItem(STORAGE_KEY, appearance);
  } catch {
    // storage refused (private window): the choice holds until the page reloads
  }
  applyAppearance(appearance);
  for (const listener of listeners) listener();
}

export function useAppearance(): [Appearance, (appearance: Appearance) => void] {
  const value = useSyncExternalStore(
    (listener) => {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    () => current,
  );
  return [value, setAppearance];
}
