"use client";

import { useSyncExternalStore } from "react";

const subscribe = () => () => {};

/**
 * False during server rendering and until React has hydrated in the browser. Forms keep their
 * submit button disabled until then: a submit before hydration would be a native GET that puts
 * the fields (passwords included) in the URL.
 */
export function useHydrated(): boolean {
  return useSyncExternalStore(
    subscribe,
    () => true,
    () => false,
  );
}
