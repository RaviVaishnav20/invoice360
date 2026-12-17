import { afterEach, describe, expect, it, vi } from "vitest";

import { fetchHealth, parseHealth } from "@/lib/health";

describe("parseHealth", () => {
  it("keeps ok values", () => {
    expect(parseHealth({ api: "ok", db: "ok", redis: "ok" })).toEqual({
      api: "ok",
      db: "ok",
      redis: "ok",
    });
  });

  it("treats unknown or missing values as errors", () => {
    expect(parseHealth({ api: "ok", db: "down" })).toEqual({
      api: "ok",
      db: "error",
      redis: "error",
    });
  });

  it("treats a non-object body as all errors", () => {
    expect(parseHealth(null)).toEqual({ api: "error", db: "error", redis: "error" });
    expect(parseHealth("ok")).toEqual({ api: "error", db: "error", redis: "error" });
  });
});

describe("fetchHealth", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("returns all errors when the API is unreachable", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("fetch failed")));
    await expect(fetchHealth("http://api.invalid")).resolves.toEqual({
      api: "error",
      db: "error",
      redis: "error",
    });
  });

  it("returns all errors on a non-2xx response", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response("", { status: 503 })));
    await expect(fetchHealth("http://api.invalid")).resolves.toEqual({
      api: "error",
      db: "error",
      redis: "error",
    });
  });
});
