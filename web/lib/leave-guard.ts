"use client";

// Asking before unsaved edits are lost (S-35.6): closing or reloading the tab, a link inside the
// app, and the browser's Back button. Nothing is asked while nothing is edited.

import { useEffect } from "react";

export const LEAVE_QUESTION = "Leave without saving? Your changes will be lost.";

/** What a click on a link needs to say whether it leaves the page in this tab. */
export type LinkClick = {
  href: string | null;
  target: string | null;
  download: boolean;
  button: number;
  modifier: boolean;
};

/**
 * True when the click leaves the current page in this tab: a plain left click on a link to another
 * page of this app. New tabs, downloads, other sites and links to a place on this same page don't.
 */
export function leavesPage(click: LinkClick, current: string): boolean {
  if (!click.href || click.download || click.button !== 0 || click.modifier) return false;
  if (click.target && click.target !== "_self") return false;
  let to: URL;
  let here: URL;
  try {
    here = new URL(current);
    to = new URL(click.href, here);
  } catch {
    return false;
  }
  if (to.origin !== here.origin) return false;
  return to.pathname !== here.pathname || to.search !== here.search;
}

// Marks the history entry the guard adds, so Back lands on the page itself and can be asked about.
const MARK = "__leaveGuard";

const marked = (): boolean =>
  typeof window.history.state === "object" &&
  window.history.state !== null &&
  MARK in window.history.state;

/**
 * Asks `question` before the page is left while `dirty`. Only one guarded form should be on the
 * page at a time. The browser's own wording is used when the tab is closed or reloaded.
 */
export function useLeaveGuard(dirty: boolean, question: string = LEAVE_QUESTION): void {
  useEffect(() => {
    if (!dirty) return;

    const onBeforeUnload = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = "";
    };

    // Capture on the document runs before the app's own link handlers, so a "no" stops both the
    // browser and the router.
    const onClick = (event: MouseEvent) => {
      const anchor = (event.target as Element | null)?.closest?.("a[href]");
      if (!(anchor instanceof HTMLAnchorElement)) return;
      const click: LinkClick = {
        href: anchor.getAttribute("href"),
        target: anchor.getAttribute("target"),
        download: anchor.hasAttribute("download"),
        button: event.button,
        modifier: event.metaKey || event.ctrlKey || event.shiftKey || event.altKey,
      };
      if (!leavesPage(click, window.location.href)) return;
      if (window.confirm(question)) return;
      event.preventDefault();
      event.stopPropagation();
    };

    // Back: an extra entry for this same page is kept on top, so Back first lands here. Then the
    // question is asked; staying puts the entry back, leaving goes back once more.
    let armed = true;
    if (!marked()) {
      window.history.pushState({ ...window.history.state, [MARK]: true }, "", window.location.href);
    }
    const onPopState = () => {
      if (!armed || marked()) return;
      if (window.confirm(question)) {
        armed = false;
        window.history.back();
      } else {
        window.history.pushState(
          { ...window.history.state, [MARK]: true },
          "",
          window.location.href,
        );
      }
    };

    const here = window.location.href;
    window.addEventListener("beforeunload", onBeforeUnload);
    document.addEventListener("click", onClick, true);
    window.addEventListener("popstate", onPopState);
    return () => {
      window.removeEventListener("beforeunload", onBeforeUnload);
      document.removeEventListener("click", onClick, true);
      window.removeEventListener("popstate", onPopState);
      // Saved, or moved on without leaving the page (Review's Next): take the extra entry away,
      // so Back doesn't stop on the same page. After a link, the router's new entry is on top.
      if (armed && marked() && window.location.href === here) window.history.back();
    };
  }, [dirty, question]);
}
