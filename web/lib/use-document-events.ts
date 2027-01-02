"use client";

import { useEffect, useRef } from "react";

import type { StatusEvent } from "@/lib/events";
import { openLiveEvents } from "@/lib/live-events";

/**
 * Calls `onStatus` for each of the signed-in user's document status changes, while the component
 * is mounted. After any error the connection reopens, waiting longer each time (S-36.10);
 * `onReconnect` is then called, so the caller can reload anything it missed meanwhile.
 */
export function useDocumentEvents(
  onStatus: (event: StatusEvent) => void,
  onReconnect: () => void,
): void {
  // The latest callbacks, without reopening the connection when they change.
  const handlers = useRef({ onStatus, onReconnect });
  useEffect(() => {
    handlers.current = { onStatus, onReconnect };
  });

  useEffect(() => {
    if (typeof EventSource === "undefined") return;
    return openLiveEvents({
      onStatus: (event) => handlers.current.onStatus(event),
      onReconnect: () => handlers.current.onReconnect(),
      online: window,
    });
  }, []);
}
