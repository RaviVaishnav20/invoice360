import { describe, expect, it } from "vitest";

import { SIGN_OUT_FAILED, requestSignOut } from "@/lib/sign-out";

const replying = (status: number) => (async () => new Response(null, { status })) as typeof fetch;

describe("requestSignOut (S-36.10)", () => {
  it("signs out when the API ends the session", async () => {
    expect(await requestSignOut(replying(204))).toEqual({ ok: true });
  });

  it("treats an already ended session as signed out", async () => {
    expect(await requestSignOut(replying(401))).toEqual({ ok: true });
  });

  it("fails when the API couldn't end the session", async () => {
    expect(await requestSignOut(replying(502))).toEqual({ ok: false, message: SIGN_OUT_FAILED });
  });

  it("fails when the request doesn't get through", async () => {
    const offline = (async () => {
      throw new TypeError("Failed to fetch");
    }) as typeof fetch;
    expect(await requestSignOut(offline)).toEqual({ ok: false, message: SIGN_OUT_FAILED });
  });
});
