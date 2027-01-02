import { describe, expect, it } from "vitest";

import {
  FIRST_RETRY_MS,
  MAX_RETRY_MS,
  backoffMs,
  openLiveEvents,
  type EventSourceLike,
} from "@/lib/live-events";

class FakeSource implements EventSourceLike {
  listeners = new Map<string, ((event: Event) => void)[]>();
  closed = false;
  addEventListener(type: string, listener: (event: Event) => void) {
    this.listeners.set(type, [...(this.listeners.get(type) ?? []), listener]);
  }
  close() {
    this.closed = true;
  }
  emit(type: string, data?: string) {
    for (const l of this.listeners.get(type) ?? []) l({ data } as unknown as Event);
  }
}

function harness() {
  const sources: FakeSource[] = [];
  const timers: { run: () => void; ms: number; cleared: boolean }[] = [];
  const statuses: string[] = [];
  let reconnects = 0;
  const onlineListeners: (() => void)[] = [];
  const close = openLiveEvents({
    onStatus: (e) => statuses.push(e.toStatus),
    onReconnect: () => reconnects++,
    create: () => {
      const s = new FakeSource();
      sources.push(s);
      return s;
    },
    setTimer: (run, ms) => {
      const t = { run, ms, cleared: false };
      timers.push(t);
      return t;
    },
    clearTimer: (t) => void ((t as { cleared: boolean }).cleared = true),
    random: () => 0,
    online: {
      addEventListener: (_: string, l: () => void) => void onlineListeners.push(l),
      removeEventListener: () => {},
    } as unknown as Pick<Window, "addEventListener" | "removeEventListener">,
  });
  return {
    sources,
    timers,
    statuses,
    reconnects: () => reconnects,
    close,
    goOnline: () => onlineListeners.forEach((l) => l()),
  };
}

const status = JSON.stringify({ document_id: "d1", to_status: "processed" });

describe("backoffMs", () => {
  it("doubles from the first wait up to the longest", () => {
    const waits = [1, 2, 3, 4, 5, 6, 7, 8].map((n) => backoffMs(n, () => 0));
    expect(waits).toEqual([1000, 2000, 4000, 8000, 16000, 30000, 30000, 30000]);
    expect(waits[0]).toBe(FIRST_RETRY_MS);
    expect(Math.max(...waits)).toBe(MAX_RETRY_MS);
  });

  it("takes off up to a fifth, so tabs don't reconnect in step", () => {
    expect(backoffMs(1, () => 1)).toBe(800);
  });
});

describe("openLiveEvents", () => {
  it("passes status events on", () => {
    const h = harness();
    h.sources[0].emit("open");
    h.sources[0].emit("status", status);
    h.sources[0].emit("status", "not json");
    expect(h.statuses).toEqual(["processed"]);
    expect(h.reconnects()).toBe(0);
  });

  it("reopens after any error, waiting longer each time, and reloads once back", () => {
    const h = harness();
    h.sources[0].emit("open");
    h.sources[0].emit("error");
    expect(h.sources[0].closed).toBe(true);
    expect(h.timers.map((t) => t.ms)).toEqual([1000]);

    h.timers[0].run();
    h.sources[1].emit("error"); // the server is still down
    expect(h.timers.map((t) => t.ms)).toEqual([1000, 2000]);

    h.timers[1].run();
    h.sources[2].emit("open");
    expect(h.reconnects()).toBe(1);

    // After a good connection the wait starts again from the first.
    h.sources[2].emit("error");
    expect(h.timers[2].ms).toBe(1000);
  });

  it("reopens even when the first connection never opened", () => {
    const h = harness();
    h.sources[0].emit("error");
    h.timers[0].run();
    h.sources[1].emit("open");
    expect(h.sources).toHaveLength(2);
    expect(h.reconnects()).toBe(0); // nothing was shown from a connection yet
  });

  it("ignores a closed connection's late events", () => {
    const h = harness();
    h.sources[0].emit("error");
    h.sources[0].emit("status", status);
    h.sources[0].emit("error");
    expect(h.statuses).toEqual([]);
    expect(h.timers).toHaveLength(1);
  });

  it("reconnects at once when the device is back online", () => {
    const h = harness();
    h.sources[0].emit("open");
    h.sources[0].emit("error");
    h.goOnline();
    expect(h.timers[0].cleared).toBe(true);
    expect(h.sources).toHaveLength(2);
    h.goOnline(); // already connecting: no second connection
    expect(h.sources).toHaveLength(2);
  });

  it("stops for good when closed", () => {
    const h = harness();
    h.sources[0].emit("error");
    h.close();
    expect(h.timers[0].cleared).toBe(true);
    h.goOnline();
    expect(h.sources).toHaveLength(1);
  });
});
