import { describe, expect, it } from "vitest";

import { loginErrorMessage } from "./login";

describe("loginErrorMessage", () => {
  it("shows the API's message for wrong password, disabled and locked", () => {
    expect(loginErrorMessage(401, { detail: "Incorrect email or password." })).toBe(
      "Incorrect email or password.",
    );
    expect(loginErrorMessage(403, { detail: "This account is disabled. Ask your admin." })).toBe(
      "This account is disabled. Ask your admin.",
    );
    expect(loginErrorMessage(429, { detail: "Too many failed attempts." })).toBe(
      "Too many failed attempts.",
    );
  });

  it("asks for both fields on a validation error", () => {
    expect(loginErrorMessage(422, { detail: [{ loc: ["body", "email"] }] })).toBe(
      "Enter your email and password.",
    );
  });

  it("never shows server internals", () => {
    expect(loginErrorMessage(500, { detail: "Traceback …" })).toMatch(/^Can't sign in/);
    expect(loginErrorMessage(0, null)).toMatch(/^Can't sign in/);
    expect(loginErrorMessage(401, null)).toBe("Incorrect email or password.");
  });
});
