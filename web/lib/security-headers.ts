/**
 * Security headers on every page (S-33.5, architecture §15).
 *
 * The CSP allows inline scripts: Next.js starts every page with an inline script, and the
 * alternative, a nonce per request, would make every page render dynamically and switch off the
 * static shells that cacheComponents and partialPrefetching give us. Everything else is locked to
 * this origin: no plugins, no framing, no other hosts to connect to or post forms to.
 *
 * - `wasm-unsafe-eval`: pdf.js decodes some PDF images with WebAssembly.
 * - `blob:` images, media and workers: camera captures and the pdf.js worker.
 * - `unsafe-eval` in development only: the dev server's fast refresh needs it.
 * - HSTS only when the app is served over HTTPS, so localhost keeps working over HTTP.
 */
export type Header = { key: string; value: string };

export function contentSecurityPolicy(dev: boolean): string {
  const script = ["'self'", "'unsafe-inline'", "'wasm-unsafe-eval'"];
  if (dev) script.push("'unsafe-eval'");
  const directives: Record<string, string[]> = {
    "default-src": ["'self'"],
    "script-src": script,
    "style-src": ["'self'", "'unsafe-inline'"],
    "img-src": ["'self'", "blob:", "data:"],
    "font-src": ["'self'", "data:"],
    "media-src": ["'self'", "blob:"],
    "worker-src": ["'self'", "blob:"],
    "connect-src": ["'self'"],
    "manifest-src": ["'self'"],
    "object-src": ["'none'"],
    "base-uri": ["'self'"],
    "form-action": ["'self'"],
    "frame-ancestors": ["'none'"],
  };
  return Object.entries(directives)
    .map(([name, values]) => `${name} ${values.join(" ")}`)
    .join("; ");
}

export function securityHeaders(baseUrl: string | undefined, dev: boolean): Header[] {
  const headers: Header[] = [
    { key: "Content-Security-Policy", value: contentSecurityPolicy(dev) },
    { key: "X-Content-Type-Options", value: "nosniff" },
    { key: "X-Frame-Options", value: "DENY" },
    { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
    {
      key: "Permissions-Policy",
      value: "camera=(self), microphone=(), geolocation=(), payment=(), usb=()",
    },
  ];
  if (baseUrl?.startsWith("https://")) {
    headers.push({ key: "Strict-Transport-Security", value: "max-age=31536000" });
  }
  return headers;
}
