// The live status connection (`GET /events`), kept open through errors (S-36.10).
//
// A browser's EventSource gives up for good when a reply isn't a 200 event stream (a proxy's 502
// while the API restarts, say), and otherwise retries every few seconds for ever. Here every error
// closes the connection, and a new one opens after a wait that doubles up to a limit, so a dropped
// connection always comes back without hammering a server that is down.

import { parseStatusEvent, type StatusEvent } from "@/lib/events";

/** The first wait after an error, and the longest. */
export const FIRST_RETRY_MS = 1_000;
export const MAX_RETRY_MS = 30_000;

/** The wait before reconnect number `attempt` (1, 2, …): doubling, capped, with a little jitter. */
export function backoffMs(attempt: number, random: () => number = Math.random): number {
  const base = Math.min(MAX_RETRY_MS, FIRST_RETRY_MS * 2 ** Math.max(0, attempt - 1));
  // Up to 20% less, so several tabs don't reconnect in step.
  return Math.round(base * (1 - 0.2 * random()));
}

/** What the connection needs from an EventSource. */
export type EventSourceLike = {
  addEventListener(type: string, listener: (event: Event) => void): void;
  close(): void;
};

export type LiveEventsOptions = {
  onStatus: (event: StatusEvent) => void;
  /** After a reconnect: anything sent meanwhile was missed, so reload. */
  onReconnect: () => void;
  create?: (url: string) => EventSourceLike;
  setTimer?: (run: () => void, ms: number) => unknown;
  clearTimer?: (timer: unknown) => void;
  random?: () => number;
  /** Where "online" is heard: reconnecting then, without waiting out the backoff. */
  online?: Pick<Window, "addEventListener" | "removeEventListener">;
};

/** Open the live status connection; the returned function closes it for good. */
export function openLiveEvents(options: LiveEventsOptions): () => void {
  const create = options.create ?? ((url: string) => new EventSource(url));
  const setTimer = options.setTimer ?? ((run, ms) => setTimeout(run, ms));
  const clearTimer =
    options.clearTimer ?? ((timer) => clearTimeout(timer as ReturnType<typeof setTimeout>));
  const random = options.random ?? Math.random;

  let source: EventSourceLike | null = null;
  let timer: unknown = null;
  let failures = 0;
  let everOpened = false;
  let stopped = false;

  const connect = () => {
    timer = null;
    if (stopped) return;
    const current = create("/api/events");
    source = current;
    current.addEventListener("open", () => {
      if (current !== source) return;
      failures = 0;
      if (everOpened) options.onReconnect();
      everOpened = true;
    });
    current.addEventListener("status", (message) => {
      if (current !== source) return;
      const event = parseStatusEvent((message as MessageEvent<string>).data);
      if (event) options.onStatus(event);
    });
    current.addEventListener("error", () => {
      if (current !== source) return;
      current.close();
      source = null;
      failures += 1;
      timer = setTimer(connect, backoffMs(failures, random));
    });
  };

  // Back online (Wi-Fi on again): try now rather than after the rest of the wait.
  const backOnline = () => {
    if (stopped || source !== null) return;
    if (timer !== null) clearTimer(timer);
    connect();
  };
  options.online?.addEventListener("online", backOnline);

  connect();
  return () => {
    stopped = true;
    if (timer !== null) clearTimer(timer);
    source?.close();
    source = null;
    options.online?.removeEventListener("online", backOnline);
  };
}
