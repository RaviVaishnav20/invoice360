import { describe, expect, it } from "vitest";

import { contentSecurityPolicy, securityHeaders } from "./security-headers";

function directives(csp: string): Map<string, string[]> {
  return new Map(
    csp.split("; ").map((part) => {
      const [name, ...values] = part.split(" ");
      return [name, values];
    }),
  );
}

function header(headers: { key: string; value: string }[], key: string): string | undefined {
  return headers.find((h) => h.key === key)?.value;
}

describe("contentSecurityPolicy", () => {
  it("keeps everything on this origin, with no plugins or framing", () => {
    const csp = directives(contentSecurityPolicy(false));
    expect(csp.get("default-src")).toEqual(["'self'"]);
    expect(csp.get("connect-src")).toEqual(["'self'"]);
    expect(csp.get("form-action")).toEqual(["'self'"]);
    expect(csp.get("object-src")).toEqual(["'none'"]);
    expect(csp.get("frame-ancestors")).toEqual(["'none'"]);
    expect(csp.get("base-uri")).toEqual(["'self'"]);
  });

  it("allows eval only in development", () => {
    expect(directives(contentSecurityPolicy(false)).get("script-src")).not.toContain(
      "'unsafe-eval'",
    );
    expect(directives(contentSecurityPolicy(true)).get("script-src")).toContain("'unsafe-eval'");
  });

  it("names no other host", () => {
    expect(contentSecurityPolicy(false)).not.toMatch(/https?:|\*/);
  });
});

describe("securityHeaders", () => {
  it("sends HSTS only over HTTPS", () => {
    const https = securityHeaders("https://invoices.example.com", false);
    expect(header(https, "Strict-Transport-Security")).toBe("max-age=31536000");
    for (const baseUrl of ["http://localhost:3000", undefined]) {
      expect(header(securityHeaders(baseUrl, true), "Strict-Transport-Security")).toBeUndefined();
    }
  });

  it("sends the rest everywhere", () => {
    const headers = securityHeaders(undefined, false);
    expect(header(headers, "X-Content-Type-Options")).toBe("nosniff");
    expect(header(headers, "X-Frame-Options")).toBe("DENY");
    expect(header(headers, "Referrer-Policy")).toBe("strict-origin-when-cross-origin");
    expect(header(headers, "Permissions-Policy")).toContain("camera=(self)");
  });
});
