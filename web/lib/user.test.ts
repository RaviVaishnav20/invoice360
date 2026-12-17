import { describe, expect, it } from "vitest";

import { initials, parseUser } from "./user";

describe("parseUser", () => {
  const body = {
    id: "0b6c2a8e-0000-4000-8000-000000000000",
    email: "you@example.com",
    display_name: "You",
    role: "admin",
    display_currency: "AED",
    home_country: null,
  };

  it("keeps only what the web app needs", () => {
    expect(parseUser(body)).toEqual({
      id: body.id,
      email: "you@example.com",
      displayName: "You",
      role: "admin",
    });
  });

  it.each([null, "x", {}, { ...body, role: "owner" }, { ...body, display_name: 1 }])(
    "rejects %j",
    (value) => {
      expect(parseUser(value)).toBeNull();
    },
  );
});

describe("initials", () => {
  it.each([
    ["Ravi Kumar Sharma", "RS"],
    ["you", "Y"],
    ["  ", "?"],
  ])("%s → %s", (name, expected) => {
    expect(initials(name)).toBe(expected);
  });
});
