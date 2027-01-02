// @vitest-environment jsdom
// The user menu (S-36.10): a failed sign-out says so, instead of leaving the session open.

import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { UserMenu } from "@/components/shell/user-menu";
import { SIGN_OUT_FAILED } from "@/lib/sign-out";
import type { CurrentUser } from "@/lib/user";

const user = {
  id: "u1",
  email: "asha@example.com",
  displayName: "Asha Rao",
  role: "user",
} as CurrentUser;

const assign = vi.fn();

beforeEach(() => {
  assign.mockClear();
  // jsdom can't navigate; the sign-in page load is seen through `location.assign`.
  vi.stubGlobal("location", { ...window.location, assign });
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

async function signOutWith(reply: () => Promise<Response>) {
  vi.stubGlobal("fetch", vi.fn(reply));
  render(<UserMenu user={user} />);
  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: "User menu" }));
  });
  await act(async () => {
    fireEvent.click(await screen.findByRole("menuitem", { name: /sign out/i }));
  });
}

describe("UserMenu sign-out", () => {
  it("goes to the sign-in page once the session has ended", async () => {
    await signOutWith(async () => new Response(null, { status: 204 }));
    expect(fetch).toHaveBeenCalledWith("/api/auth/logout", { method: "POST" });
    expect(assign).toHaveBeenCalledWith("/sign-in");
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("shows an error and stays signed in when sign-out fails", async () => {
    await signOutWith(async () => new Response(null, { status: 502 }));
    expect(assign).not.toHaveBeenCalled();
    expect((await screen.findByRole("alert")).textContent).toBe(SIGN_OUT_FAILED);
    // The menu stays open, and Sign out can be tried again.
    const item = screen.getByRole("menuitem", { name: /sign out/i });
    expect(item.getAttribute("aria-disabled")).not.toBe("true");
  });

  it("shows an error when offline", async () => {
    await signOutWith(async () => {
      throw new TypeError("Failed to fetch");
    });
    expect(assign).not.toHaveBeenCalled();
    expect((await screen.findByRole("alert")).textContent).toBe(SIGN_OUT_FAILED);
  });
});
