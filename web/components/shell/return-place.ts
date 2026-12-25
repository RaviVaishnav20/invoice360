"use client";

import { useCallback, useEffect, useLayoutEffect, useRef } from "react";
import { usePathname, useSearchParams } from "next/navigation";

import { useOrigin } from "@/components/shell/back-link";
import { readSnapshot, saveSnapshot, takeReturn } from "@/lib/origin";

export const DOC_PARAM = "doc";
const NO_KEYS: readonly string[] = [];

/**
 * The document open in a list's side panel, kept in the URL (`?doc=`) so that the page a link
 * carries as `from` reopens it on the way back (S-34.10). The URL changes with the browser's own
 * `history.replaceState`, which Next.js follows without asking the server for the page again: a
 * router navigation would hold the panel back for a round trip.
 */
export function useDocParam(
  name = DOC_PARAM,
  /** Keys that belong to the document opened before, dropped on every change. */
  drop: readonly string[] = NO_KEYS,
): [string | null, (id: string | null) => void] {
  const pathname = usePathname();
  const searchParams = useSearchParams();
  const doc = searchParams.get(name);
  const set = useCallback(
    (id: string | null) => {
      const params = new URLSearchParams(window.location.search);
      if (id) params.set(name, id);
      else params.delete(name);
      for (const key of drop) params.delete(key);
      const query = params.toString();
      window.history.replaceState(null, "", query ? `${pathname}?${query}` : pathname);
    },
    [pathname, name, drop],
  );
  return [doc, set];
}

/** When the browser's own Back or Forward last moved, so a list it returns to counts as a return. */
let lastPopState = 0;
if (typeof window !== "undefined") {
  window.addEventListener("popstate", () => {
    lastPopState = Date.now();
  });
}
const POPSTATE_WINDOW_MS = 1500;
const RESTORE_TRIES = 40;
const RESTORE_EVERY_MS = 50;

/** The return last taken, so React's second run of an effect in development still sees it. */
let lastTaken = { url: "", at: 0 };

/** True when arriving at `url` is a return: marked by a Back link, or the browser's Back. */
function isReturn(url: string): boolean {
  const now = Date.now();
  if (takeReturn(window.sessionStorage, url)) {
    lastTaken = { url, at: now };
    return true;
  }
  if (lastTaken.url === url && now - lastTaken.at < POPSTATE_WINDOW_MS) return true;
  return now - lastPopState < POPSTATE_WINDOW_MS;
}

/**
 * Keeps the page's place (scroll, plus `extra` such as open batches) in `sessionStorage` under its
 * URL, and puts it back when the page is reached again through a Back link or the browser's Back,
 * once `ready` (its list has loaded). A new visit from the menu starts at the top (S-34.10).
 *
 * Next.js keeps a page left behind alive but hidden (`cacheComponents`), and shows it again on the
 * way back instead of mounting it anew; React runs its effects again each time it is shown. So
 * every arrival is decided in an effect, never once per mount.
 */
export function useRestoreOnReturn<T = unknown>(
  ready: boolean,
  options: { extra?: T; onRestoreExtra?: (extra: T) => void } = {},
): void {
  const url = useOrigin();
  const extra = useRef(options.extra);
  const onRestoreExtra = useRef(options.onRestoreExtra);
  useEffect(() => {
    extra.current = options.extra;
    onRestoreExtra.current = options.onRestoreExtra;
  });

  // On each arrival (shown, or a new URL): is this a return? Until the place is back (or it isn't
  // a return), nothing is saved, so the top the page opens at can't overwrite the place.
  const returning = useRef(false);
  const settled = useRef(false);
  useLayoutEffect(() => {
    returning.current = isReturn(url);
    settled.current = !returning.current;
    return () => {
      settled.current = false;
    };
  }, [url]);

  // Save on every scroll and whenever `extra` changes. Layout effect, so the listener is gone
  // before the next page scrolls to its top.
  useLayoutEffect(() => {
    let frame = 0;
    const save = () => {
      frame = 0;
      if (!settled.current) return;
      if (`${window.location.pathname}${window.location.search}` !== url) return;
      saveSnapshot(window.sessionStorage, url, { scrollY: window.scrollY, extra: extra.current });
    };
    const onScroll = () => {
      if (!frame) frame = requestAnimationFrame(save);
    };
    window.addEventListener("scroll", onScroll, { passive: true });
    window.addEventListener("pagehide", save);
    save();
    return () => {
      if (frame) cancelAnimationFrame(frame);
      window.removeEventListener("scroll", onScroll);
      window.removeEventListener("pagehide", save);
    };
  }, [url, options.extra]);

  useEffect(() => {
    if (!ready || settled.current || !returning.current) return;
    const snapshot = readSnapshot(window.sessionStorage, url);
    if (!snapshot) {
      settled.current = true;
      return;
    }
    if (snapshot.extra !== undefined) onRestoreExtra.current?.(snapshot.extra as T);
    // Content loaded after the list (an open batch's documents) can still grow the page: try for a
    // moment until the place can be reached.
    let tries = 0;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const attempt = () => {
      window.scrollTo({ top: snapshot.scrollY, behavior: "instant" });
      tries += 1;
      if (Math.abs(window.scrollY - snapshot.scrollY) <= 2 || tries >= RESTORE_TRIES) {
        settled.current = true;
        return;
      }
      timer = setTimeout(attempt, RESTORE_EVERY_MS);
    };
    timer = setTimeout(attempt, 0);
    return () => {
      if (timer) clearTimeout(timer);
    };
  }, [ready, url]);
}
