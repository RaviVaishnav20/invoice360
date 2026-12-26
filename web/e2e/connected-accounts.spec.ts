import { expect, test, type Page } from "@playwright/test";

import { SIGN_IN_TIMEOUT } from "./timeouts";

// Connected accounts (S-30.2). Google itself is never reached: the sign-in address is caught
// here, and Google's return is played by opening /settings?google=<result> directly. Approving on
// Google's screen is the manual "Test it" step.
const PASSWORD = process.env.E2E_PASSWORD ?? "";
const USER_EMAIL = "e2e-user@example.com";

test.beforeAll(() => {
  if (!PASSWORD) throw new Error("Set E2E_PASSWORD (make e2e does this).");
});

async function signIn(page: Page, email: string) {
  await page.goto("/sign-in");
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByTestId("app-shell")).toBeVisible({ timeout: SIGN_IN_TIMEOUT });
  await page.locator("html[data-hydrated]").waitFor({ state: "attached" });
}

test("Connect Google sends the browser to Google's sign-in, with state and PKCE", async ({
  page,
}) => {
  await signIn(page, USER_EMAIL);
  await page.goto("/settings");
  const section = page.locator("#connected-accounts");
  await expect(section.getByRole("heading", { name: "Connected accounts" })).toBeVisible();
  await expect(section).toContainText(
    "Your admin can see invoices imported from your Gmail, but not your emails.",
  );

  const start = await page.request.post("/api/oauth/google/start");
  test.skip(start.status() === 503, "Google isn't configured in .env (docs/setup/google.md)");

  await page.route("https://accounts.google.com/**", (route) =>
    route.fulfill({ status: 200, contentType: "text/html", body: "<p>Google sign-in</p>" }),
  );
  await section.getByRole("button", { name: "Connect Google" }).click();
  await page.waitForURL(/^https:\/\/accounts\.google\.com\//);
  const url = new URL(page.url());
  expect(url.searchParams.get("scope")).toBe("https://www.googleapis.com/auth/gmail.readonly");
  expect(url.searchParams.get("access_type")).toBe("offline");
  expect(url.searchParams.get("code_challenge_method")).toBe("S256");
  expect(url.searchParams.get("state")).toBeTruthy();
});

test("Google's answer is shown once, then taken out of the address", async ({ page }) => {
  await signIn(page, USER_EMAIL);
  await page.goto("/settings?google=denied#connected-accounts");
  const section = page.locator("#connected-accounts");
  await expect(section.getByRole("alert")).toHaveText(
    "Google wasn't connected: access was not allowed.",
  );
  await expect(page).toHaveURL(/\/settings#connected-accounts$/);

  // A forged return is refused by the API and explained.
  await page.goto("/api/oauth/google/callback?state=forged&code=x");
  await expect(page).toHaveURL(/\/settings#connected-accounts$/);
  await expect(section.getByRole("alert")).toHaveText(
    "That Google sign-in expired. Click Connect Google to try again.",
  );
});

// S-30.3: an account Google refused. The API's list is played here (a real refused token needs a
// real Google account: the manual "Test it" step), and so are the reconnect and disconnect calls.
const BROKEN = {
  id: "11111111-1111-4111-8111-111111111111",
  provider: "google",
  email: "e2e.gmail@gmail.com",
  status: "needs_reconnect",
  connected_at: "2026-12-16T08:00:00Z",
  last_sync_at: null,
};

async function playAccounts(page: Page, accounts: object[]) {
  let list = accounts;
  const calls: string[] = [];
  await page.route("**/api/connected-accounts**", async (route) => {
    const request = route.request();
    if (request.method() === "DELETE") {
      calls.push(`DELETE ${new URL(request.url()).pathname}${new URL(request.url()).search}`);
      list = [];
      await route.fulfill({ status: 204 });
      return;
    }
    await route.fulfill({ status: 200, contentType: "application/json", json: list });
  });
  return calls;
}

test("a refused account shows the banner on every page, and Reconnect picks its address", async ({
  page,
}) => {
  await playAccounts(page, [BROKEN]);
  await signIn(page, USER_EMAIL);
  const banner = page.getByTestId("gmail-reconnect-banner");
  await expect(banner).toHaveText(/Gmail needs reconnecting: e2e\.gmail@gmail\.com/);

  await banner.getByRole("link", { name: "Reconnect" }).click();
  await expect(page).toHaveURL(/\/settings#connected-accounts$/);
  const row = page.getByRole("listitem", { name: "e2e.gmail@gmail.com" });
  await expect(row).toContainText("Needs reconnecting");

  let started = "";
  await page.route("**/api/oauth/google/start**", async (route) => {
    started = route.request().url();
    await route.fulfill({
      status: 200,
      json: {
        url: "https://accounts.google.com/o/oauth2/v2/auth?login_hint=e2e.gmail%40gmail.com",
      },
    });
  });
  await page.route("https://accounts.google.com/**", (route) =>
    route.fulfill({ status: 200, contentType: "text/html", body: "<p>Google sign-in</p>" }),
  );
  await row.getByRole("button", { name: "Reconnect" }).click();
  await page.waitForURL(/^https:\/\/accounts\.google\.com\//);
  expect(new URL(started).searchParams.get("account")).toBe(BROKEN.id);
});

test("disconnect asks about imported documents, then the banner goes", async ({ page }) => {
  const calls = await playAccounts(page, [BROKEN]);
  await signIn(page, USER_EMAIL);
  await page.goto("/settings#connected-accounts");
  const row = page.getByRole("listitem", { name: "e2e.gmail@gmail.com" });
  await row.getByRole("button", { name: "Disconnect" }).click();

  const confirm = row.getByTestId("disconnect-confirm");
  await expect(confirm.getByLabel("Keep imported documents")).toBeChecked();
  await confirm.getByRole("button", { name: "Cancel" }).click();
  await expect(confirm).toBeHidden();
  expect(calls).toEqual([]);

  await row.getByRole("button", { name: "Disconnect" }).click();
  await confirm.getByLabel("Delete imported documents and their invoices").check();
  await confirm.getByRole("button", { name: "Disconnect" }).click();

  const section = page.locator("#connected-accounts");
  await expect(section.getByRole("status")).toHaveText(
    "Disconnected e2e.gmail@gmail.com and deleted its imported documents.",
  );
  await expect(section).toContainText("No accounts connected.");
  await expect(page.getByTestId("gmail-reconnect-banner")).toBeHidden();
  expect(calls).toEqual([`DELETE /api/connected-accounts/${BROKEN.id}?documents=delete`]);
});
