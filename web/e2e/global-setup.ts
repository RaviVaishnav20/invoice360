import { request, type FullConfig } from "@playwright/test";

/**
 * Warm the app before the first test: right after `make up` the first page and the first sign-in
 * can take longer than a test waits (a cold start), which failed whichever test ran first. One
 * load of the sign-in page and one sign-in as the e2e user, retried for up to a minute.
 */
export default async function globalSetup(config: FullConfig): Promise<void> {
  const baseURL = config.projects[0]?.use.baseURL ?? "http://localhost:3000";
  const password = process.env.E2E_PASSWORD ?? "";
  const context = await request.newContext({ baseURL });
  const deadline = Date.now() + 60_000;
  try {
    for (;;) {
      try {
        const page = await context.get("/sign-in", { timeout: 30_000 });
        const login = password
          ? await context.post("/api/auth/login", {
              data: { email: "e2e-user@example.com", password },
              timeout: 30_000,
            })
          : null;
        if (page.ok() && (login === null || login.ok())) return;
      } catch {
        // not up yet
      }
      if (Date.now() > deadline) return; // the tests report what's wrong
      await new Promise((resolve) => setTimeout(resolve, 2_000));
    }
  } finally {
    await context.dispose();
  }
}
