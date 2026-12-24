import { readdirSync } from "node:fs";
import path from "node:path";

import { request, type APIRequestContext, type FullConfig } from "@playwright/test";

/**
 * Warm the app before the first test. Right after `make up` the first page and the first sign-in
 * can take longer than a test waits (a cold start), which failed whichever test ran first: one
 * load of the sign-in page and one sign-in, retried for up to a minute.
 *
 * Then every page is loaded once. The dev server compiles a page the first time it is asked for,
 * which can take longer than an assertion waits (a link that seems to do nothing, or the
 * "Compiling…" badge showing mid-test). Signed in as the e2e admin: the user is sent away from
 * the admin pages before they render, so they wouldn't be compiled.
 */
export default async function globalSetup(config: FullConfig): Promise<void> {
  const baseURL = config.projects[0]?.use.baseURL ?? "http://localhost:3000";
  const password = process.env.E2E_PASSWORD ?? "";
  const context = await request.newContext({ baseURL });
  try {
    const signedIn = await signIn(context, password);
    if (signedIn) await warmPages(context);
  } finally {
    await context.dispose();
  }
}

async function signIn(context: APIRequestContext, password: string): Promise<boolean> {
  const deadline = Date.now() + 60_000;
  for (;;) {
    try {
      const page = await context.get("/sign-in", { timeout: 30_000 });
      const login = password
        ? await context.post("/api/auth/login", {
            data: { email: "e2e-admin@example.com", password },
            timeout: 30_000,
          })
        : null;
      if (page.ok() && login !== null && login.ok()) return true;
      if (page.ok() && login === null) return false;
    } catch {
      // not up yet
    }
    if (Date.now() > deadline) return false; // the tests report what's wrong
    await new Promise((resolve) => setTimeout(resolve, 2_000));
  }
}

const SAMPLE_ID = "00000000-0000-0000-0000-000000000000";

/** Every page under app/, as a path: route groups dropped, a sample id for each [param]. */
export function pagePaths(appDir: string): string[] {
  const paths: string[] = [];
  const walk = (dir: string, segments: string[]) => {
    for (const entry of readdirSync(dir, { withFileTypes: true })) {
      if (entry.isFile() && entry.name === "page.tsx") paths.push("/" + segments.join("/"));
      if (!entry.isDirectory()) continue;
      const name = entry.name;
      if (name.startsWith("_") || name.startsWith("@")) continue;
      const segment = /^\(.*\)$/.test(name) ? null : /^\[.*\]$/.test(name) ? SAMPLE_ID : name;
      walk(path.join(dir, name), segment === null ? segments : [...segments, segment]);
    }
  };
  walk(appDir, []);
  return paths.sort();
}

async function warmPages(context: APIRequestContext): Promise<void> {
  const appDir = path.join(__dirname, "..", "app");
  for (const page of pagePaths(appDir)) {
    try {
      await context.get(page, { timeout: 60_000, maxRedirects: 0 });
    } catch {
      // a page that fails to load fails its own tests, with a clearer message
    }
  }
}
