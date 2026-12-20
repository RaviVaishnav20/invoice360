import { describe, expect, it } from "vitest";

import { devOrigins } from "./dev-origins";

describe("devOrigins", () => {
  it("allows the HTTPS hostname", () => {
    expect(devOrigins("https://invoices.example.com")).toEqual(["invoices.example.com"]);
    expect(devOrigins("https://invoices.example.com/")).toEqual(["invoices.example.com"]);
  });

  it("adds nothing for localhost, which is always allowed", () => {
    expect(devOrigins("http://localhost:3000")).toEqual([]);
    expect(devOrigins("http://127.0.0.1:3000")).toEqual([]);
  });

  it("adds nothing when unset or not a URL", () => {
    expect(devOrigins(undefined)).toEqual([]);
    expect(devOrigins("")).toEqual([]);
    expect(devOrigins("not a url")).toEqual([]);
  });
});
