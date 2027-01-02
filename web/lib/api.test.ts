import { afterEach, describe, expect, it, vi } from "vitest";

import { TIME_ZONE_HEADER, apiErrorMessage, apiHeaders, callApi } from "./api";

describe("apiErrorMessage", () => {
  it("shows the API's message for expected errors", () => {
    expect(apiErrorMessage(409, { detail: "A user with this email already exists." })).toBe(
      "A user with this email already exists.",
    );
    expect(apiErrorMessage(400, { detail: "Your current password is incorrect." })).toBe(
      "Your current password is incorrect.",
    );
  });

  it("never shows validation internals or server errors", () => {
    expect(apiErrorMessage(422, { detail: [{ msg: "String should have…" }] })).toBe(
      "Check the form and try again.",
    );
    expect(apiErrorMessage(500, { detail: "Traceback" })).toMatch(/^Something went wrong/);
    expect(apiErrorMessage(409, null)).toMatch(/^Something went wrong/);
  });
});

describe("callApi", () => {
  afterEach(() => vi.unstubAllGlobals());

  function stubFetch(status: number, body: unknown) {
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify(body), { status }));
    vi.stubGlobal("fetch", fetchMock);
    return fetchMock;
  }

  it("sends JSON through the /api pass-through", async () => {
    const fetchMock = stubFetch(200, { id: "1" });
    const result = await callApi("PATCH", "/auth/me", { display_name: "A" });
    expect(result).toEqual({ ok: true, data: { id: "1" } });
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe("/api/auth/me");
    expect(init.method).toBe("PATCH");
    expect(JSON.parse(init.body)).toEqual({ display_name: "A" });
  });

  it("goes to sign-in when the session has ended", async () => {
    stubFetch(401, { detail: "Not signed in." });
    const assign = vi.fn();
    vi.stubGlobal("window", { location: { assign } });
    const result = await callApi("GET", "/admin/users");
    expect(result.ok).toBe(false);
    expect(assign).toHaveBeenCalledWith("/sign-in");
  });

  it("returns a message on failure and on network errors", async () => {
    stubFetch(403, { detail: "Only admins can do this." });
    expect(await callApi("GET", "/admin/users")).toEqual({
      ok: false,
      status: 403,
      message: "Only admins can do this.",
    });
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("offline")));
    expect(await callApi("GET", "/admin/users")).toMatchObject({ ok: false, status: 0 });
  });
});

describe("apiHeaders (S-36.10)", () => {
  it("sends the device's time zone, and the content type with a body", () => {
    expect(apiHeaders(false, "Asia/Kolkata")).toEqual({ [TIME_ZONE_HEADER]: "Asia/Kolkata" });
    expect(apiHeaders(true, "Asia/Dubai")).toEqual({
      [TIME_ZONE_HEADER]: "Asia/Dubai",
      "content-type": "application/json",
    });
  });

  it("leaves the time zone out when the browser doesn't give one", () => {
    expect(apiHeaders(true, null)).toEqual({ "content-type": "application/json" });
  });

  it("reads the device's time zone by default", () => {
    expect(apiHeaders(false)[TIME_ZONE_HEADER]).toBe(
      Intl.DateTimeFormat().resolvedOptions().timeZone,
    );
  });
});
