import type { NextConfig } from "next";

import { devOrigins } from "./lib/dev-origins";
import { securityHeaders } from "./lib/security-headers";

const API_URL = process.env.API_INTERNAL_URL ?? "http://localhost:8000";

const nextConfig: NextConfig = {
  // The HTTPS hostname for phones (S-16.1): without it the dev server refuses its own scripts
  // to any host but localhost.
  allowedDevOrigins: devOrigins(process.env.APP_BASE_URL),
  cacheComponents: true,
  // The production image (S-36.8) runs .next/standalone/server.js: only the files it needs.
  output: "standalone",
  experimental: {
    // proxy.ts makes Next.js buffer every request body, /api/* included, and it silently cuts
    // the body at this size (default 10 MB). Uploads go through /api/documents: one file is at
    // most 25 MB, and lib/upload.ts keeps a combined upload under this (MAX_REQUEST_BYTES).
    proxyClientMaxBodySize: "100mb",
  },
  // The browser talks only to the web app; /api/* is passed through to the FastAPI service, so
  // the session cookie is first-party and no CORS is needed.
  async headers() {
    return [
      {
        // CSP, HSTS and the rest (S-33.5) on every page. Next.js passes /api/* answers through
        // without these; the API sets its own (api/app/security_headers.py).
        source: "/:path*",
        headers: securityHeaders(process.env.APP_BASE_URL, process.env.NODE_ENV === "development"),
      },
      {
        // The service worker (S-16.2): always checked for a new version, never served stale.
        source: "/sw.js",
        headers: [
          { key: "Cache-Control", value: "no-cache, no-store, must-revalidate" },
          { key: "Service-Worker-Allowed", value: "/" },
          { key: "Content-Type", value: "application/javascript; charset=utf-8" },
        ],
      },
    ];
  },
  async rewrites() {
    return [
      { source: "/api/:path*", destination: `${API_URL}/:path*` },
      // The Android share target (S-16.4): the API stores the files and redirects to /upload.
      { source: "/share", destination: `${API_URL}/share` },
    ];
  },
  partialPrefetching: true,
  turbopack: {
    rules: {
      "*.css": {
        loaders: ["@tailwindcss/turbopack"],
        as: "*.css",
      },
    },
  },
};

export default nextConfig;
