"use client";

import { useEffect, useRef } from "react";

import { parseStatusEvent, type StatusEvent } from "@/lib/events";

/**
 * Calls `onStatus` for each of the signed-in user's document status changes, while the component
 * is mounted. The browser reconnects by itself after a dropped connection; `onReconnect` is then
 * called, so the caller can reload anything it missed meanwhile.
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
    const source = new EventSource("/api/events");
    let opened = false;
    source.addEventListener("open", () => {
      if (opened) handlers.current.onReconnect();
      opened = true;
    });
    source.addEventListener("status", (message) => {
      const event = parseStatusEvent((message as MessageEvent<string>).data);
      if (event) handlers.current.onStatus(event);
    });
    return () => source.close();
  }, []);
}
