"use client";

import { useEffect, useSyncExternalStore } from "react";

import type { BeforeInstallPromptEvent } from "@/lib/install";

// Chrome fires `beforeinstallprompt` once, early, on whatever page loads first; it is kept here
// so the Scan page can offer it later.
let deferred: BeforeInstallPromptEvent | null = null;
const listeners = new Set<() => void>();
const notify = () => listeners.forEach((listener) => listener());

function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

/** Chrome's saved install prompt, or null when the browser hasn't offered one. */
export function useInstallPrompt(): {
  prompt: BeforeInstallPromptEvent | null;
  clear: () => void;
} {
  const prompt = useSyncExternalStore(
    subscribe,
    () => deferred,
    () => null,
  );
  return {
    prompt,
    clear: () => {
      deferred = null;
      notify();
    },
  };
}

/**
 * Registers the service worker that makes the app installable and caches its shell (S-16.2),
 * and keeps the browser's install prompt for later.
 */
export function ServiceWorker() {
  useEffect(() => {
    const onPrompt = (event: Event) => {
      event.preventDefault(); // shown from our own button instead of the browser's banner
      deferred = event as BeforeInstallPromptEvent;
      notify();
    };
    const onInstalled = () => {
      deferred = null;
      notify();
    };
    window.addEventListener("beforeinstallprompt", onPrompt);
    window.addEventListener("appinstalled", onInstalled);
    if ("serviceWorker" in navigator) {
      // Registration fails on plain HTTP other than localhost; the app still works without it.
      navigator.serviceWorker.register("/sw.js", { scope: "/" }).catch(() => undefined);
    }
    return () => {
      window.removeEventListener("beforeinstallprompt", onPrompt);
      window.removeEventListener("appinstalled", onInstalled);
    };
  }, []);
  return null;
}
