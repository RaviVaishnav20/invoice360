import type { NextConfig } from "next";

const API_URL = process.env.API_INTERNAL_URL ?? "http://localhost:8000";

const nextConfig: NextConfig = {
  cacheComponents: true,
  experimental: {
    // proxy.ts makes Next.js buffer every request body, /api/* included, and it silently cuts
    // the body at this size (default 10 MB). Uploads go through /api/documents: one file is at
    // most 25 MB, and lib/upload.ts keeps a combined upload under this (MAX_REQUEST_BYTES).
    proxyClientMaxBodySize: "100mb",
  },
  // The browser talks only to the web app; /api/* is passed through to the FastAPI service, so
  // the session cookie is first-party and no CORS is needed.
  async rewrites() {
    return [{ source: "/api/:path*", destination: `${API_URL}/:path*` }];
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
