import { expect, test, type Page } from "@playwright/test";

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
  await expect(page.getByTestId("app-shell")).toBeVisible();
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
