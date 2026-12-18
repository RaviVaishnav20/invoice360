import { describe, expect, it } from "vitest";

import {
  REVIEW_QUEUE_PATH,
  positionLabel,
  providerLabel,
  queueFromPage,
  step,
  withoutItem,
  type Queue,
} from "@/lib/review";

const q = (ids: string[], index: number, total = ids.length): Queue => ({ ids, index, total });

describe("review queue", () => {
  it("asks for needs_review invoices, oldest first", () => {
    const params = new URLSearchParams(REVIEW_QUEUE_PATH.split("?")[1]);
    expect(REVIEW_QUEUE_PATH.startsWith("/invoices?")).toBe(true);
    expect(params.get("status")).toBe("needs_review");
    expect(params.get("sort")).toBe("date");
    expect(params.get("order")).toBe("asc");
    expect(params.get("offset")).toBe("0");
  });

  it("builds the queue from a list page", () => {
    expect(queueFromPage({ items: [{ id: "a" }, { id: "b" }], total: 7 })).toEqual(
      q(["a", "b"], 0, 7),
    );
    expect(queueFromPage({ items: [], total: 0 })).toEqual(q([], -1, 0));
    expect(queueFromPage(null)).toEqual(q([], -1, 0));
  });

  it("shows the next item after the current one leaves", () => {
    expect(withoutItem(q(["a", "b", "c"], 0), "a")).toEqual(q(["b", "c"], 0));
    expect(withoutItem(q(["a", "b", "c"], 1), "b")).toEqual(q(["a", "c"], 1));
  });

  it("falls back to the one before when the last item leaves", () => {
    expect(withoutItem(q(["a", "b", "c"], 2), "c")).toEqual(q(["a", "b"], 1));
  });

  it("keeps showing the same item when another one leaves", () => {
    expect(withoutItem(q(["a", "b", "c"], 2), "a")).toEqual(q(["b", "c"], 1));
    expect(withoutItem(q(["a", "b", "c"], 0), "c")).toEqual(q(["a", "b"], 0));
  });

  it("is empty after the only item leaves, and ignores unknown ids", () => {
    expect(withoutItem(q(["a"], 0), "a")).toEqual(q([], -1, 0));
    expect(withoutItem(q(["a"], 0), "x")).toEqual(q(["a"], 0));
  });

  it("counts items beyond the loaded page", () => {
    expect(withoutItem(q(["a", "b"], 0, 60), "a")).toEqual(q(["b"], 0, 59));
  });

  it("steps within the queue only", () => {
    expect(step(q(["a", "b"], 0), 1).index).toBe(1);
    expect(step(q(["a", "b"], 1), 1).index).toBe(1);
    expect(step(q(["a", "b"], 0), -1).index).toBe(0);
  });

  it("labels the position and providers", () => {
    expect(positionLabel(q(["a", "b"], 1, 5))).toBe("2 of 5");
    expect(positionLabel(q([], -1, 0))).toBe("");
    expect(providerLabel("gpt")).toBe("GPT");
    expect(providerLabel("claude")).toBe("Claude");
  });
});
