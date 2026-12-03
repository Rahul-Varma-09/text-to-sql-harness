/**
 * Screen-width breakpoints for layout that CSS alone can't do (P4.6): rendering something in a
 * different place, not just hiding a copy of it, so assistive tech never meets two of it.
 * Matches Tailwind's ``lg`` (64rem).
 */
import { useMemo, useSyncExternalStore } from "react";

export const WIDE = "(min-width: 64rem)";

function subscribe(query: string) {
  return (onChange: () => void) => {
    const media = window.matchMedia?.(query);
    media?.addEventListener("change", onChange);
    return () => media?.removeEventListener("change", onChange);
  };
}

/** Whether ``query`` matches now; true where the browser can't tell (tests, old engines). */
export function useMediaQuery(query: string): boolean {
  const listen = useMemo(() => subscribe(query), [query]);
  return useSyncExternalStore(listen, () => window.matchMedia?.(query).matches ?? true);
}

/** At least ``lg`` wide: the sidebar and side panels sit beside the content. */
export const useWideScreen = () => useMediaQuery(WIDE);
