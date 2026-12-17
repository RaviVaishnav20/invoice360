import { describe, expect, it } from "vitest";

import { MIN_PASSWORD_LENGTH, generatePassword, newPasswordProblem } from "./profile";

describe("newPasswordProblem", () => {
  it("needs the minimum length and a matching confirmation", () => {
    expect(newPasswordProblem("short")).toMatch(/at least 10/);
    expect(newPasswordProblem("long enough pass", "different")).toBe("The passwords don't match.");
    expect(newPasswordProblem("long enough pass", "long enough pass")).toBeNull();
    expect(newPasswordProblem("long enough pass")).toBeNull();
  });
});

describe("generatePassword", () => {
  it("is long enough, readable and random", () => {
    const a = generatePassword();
    expect(a.length).toBeGreaterThanOrEqual(MIN_PASSWORD_LENGTH);
    expect(a).not.toMatch(/[0O1lI]/);
    expect(generatePassword()).not.toBe(a);
  });
});
