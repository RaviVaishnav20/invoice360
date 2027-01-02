import { describe, expect, it } from "vitest";

import { announceViewAsChange, onViewAsChange } from "@/lib/tab-sync";

/** Channels on one fake origin: a message reaches every other open channel. */
function fakeOrigin() {
  type Fake = {
    onmessage: ((event: MessageEvent) => void) | null;
    postMessage: (data: unknown) => void;
    close: () => void;
    closed: boolean;
  };
  const open: Fake[] = [];
  const make = (): Fake => {
    const channel: Fake = {
      onmessage: null,
      closed: false,
      postMessage: (data) => {
        for (const other of open) {
          if (other !== channel && !other.closed) other.onmessage?.({ data } as MessageEvent);
        }
      },
      close: () => {
        channel.closed = true;
      },
    };
    open.push(channel);
    return channel;
  };
  return { make, open };
}

describe("tab sync (S-36.10)", () => {
  it("another tab hears that view as changed", () => {
    const origin = fakeOrigin();
    let reloads = 0;
    const stop = onViewAsChange(() => reloads++, origin.make, "tab-b");
    announceViewAsChange(origin.make, "tab-a");
    expect(reloads).toBe(1);
    stop();
    announceViewAsChange(origin.make, "tab-a");
    expect(reloads).toBe(1);
  });

  it("the tab that changed it doesn't reload itself", () => {
    // Its own listener is another channel of the same name, so it hears the message too.
    const origin = fakeOrigin();
    let reloads = 0;
    onViewAsChange(() => reloads++, origin.make, "tab-a");
    announceViewAsChange(origin.make, "tab-a");
    expect(reloads).toBe(0);
  });

  it("ignores other messages", () => {
    const origin = fakeOrigin();
    let reloads = 0;
    onViewAsChange(() => reloads++, origin.make);
    const other = origin.make();
    other.postMessage({ type: "something-else" });
    other.postMessage(null);
    expect(reloads).toBe(0);
  });

  it("closes the channel it sent on", () => {
    const origin = fakeOrigin();
    announceViewAsChange(origin.make);
    expect(origin.open[0].closed).toBe(true);
  });

  it("does nothing where BroadcastChannel is missing", () => {
    expect(() => announceViewAsChange(() => null)).not.toThrow();
    expect(
      onViewAsChange(
        () => {},
        () => null,
      ),
    ).toBeTypeOf("function");
  });
});
