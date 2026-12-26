import { expect, test, type Page } from "@playwright/test";

import { SIGN_IN_TIMEOUT } from "./timeouts";

// Read-only: the e2e runs against the dev database, where a saved type version can never be
// deleted. Creating, activating and rolling back versions is covered by the API tests
// (api/tests/test_type_admin.py). `make e2e` seeds the admin and the invoice types first.
const PASSWORD = process.env.E2E_PASSWORD ?? "";
const ADMIN_EMAIL = "e2e-admin@example.com";
const KEY = "amazon.ae.tax_invoice";

test.beforeAll(() => {
  if (!PASSWORD) throw new Error("Set E2E_PASSWORD (make e2e does this).");
});

async function signIn(page: Page) {
  await page.goto("/sign-in");
  await page.getByLabel("Email").fill(ADMIN_EMAIL);
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByTestId("app-shell")).toBeVisible({ timeout: SIGN_IN_TIMEOUT });
  await page.locator("html[data-hydrated]").waitFor({ state: "attached" });
}

test("admin sees the invoice types and opens one", async ({ page }) => {
  await signIn(page);
  await page.goto("/invoice-types");
  await expect(page.getByRole("heading", { name: "Invoice types" })).toBeVisible();
  const row = page.getByTestId("type-row").filter({ hasText: KEY });
  await expect(row).toBeVisible();

  await row.getByRole("link").click();
  await expect(page).toHaveURL(
    new RegExp(`/invoice-types/${KEY.replaceAll(".", "\\.")}\\?from=%2Finvoice-types$`),
  );
  await expect(page.getByTestId("type-key")).toHaveText(KEY);
  await expect(page.getByTestId("version-row").filter({ hasText: "Active" })).toHaveCount(1);
  await expect(page.getByLabel("Prompt", { exact: true })).toContainText("{region_rules}");
  await expect(page.getByText("Aliases", { exact: true })).toBeVisible();
  await expect(page.getByText("Test on sample", { exact: true })).toBeVisible();
});

// The regression gate (S-33.1), against a mocked v2: activating it is tested, refused with the
// failing metrics, then switched on with "Activate anyway" and a reason. Nothing is written.
test("activating a version that scores lower is refused, then overridden", async ({ page }) => {
  const checks = [
    {
      name: "field_accuracy",
      label: "Field accuracy",
      baseline: 1,
      candidate: 0.8333,
      drop: 0.1667,
      failed: true,
    },
    { name: "line_items", label: "Line items", baseline: 1, candidate: 1, drop: 0, failed: false },
    {
      name: "validators",
      label: "Validators passed",
      baseline: 1,
      candidate: 0.5,
      drop: 0.5,
      failed: true,
    },
  ];
  const gate = (status: string) => ({
    id: "00000000-0000-4000-8000-000000000033",
    status,
    baseline_version: 1,
    tolerance: "0.0200",
    scores:
      status === "testing"
        ? null
        : { documents: 4, failing: ["field_accuracy", "validators"], checks },
    error: null,
    override_reason: status === "overridden" ? "Totals are fixed in v3" : null,
    created_at: "2026-12-24T10:00:00Z",
    finished_at: status === "testing" ? null : "2026-12-24T10:01:00Z",
    overridden_at: null,
  });
  let status: string | null = null;
  let polls = 0;
  let reason: string | null = null;

  await page.route(`**/api/admin/types/${KEY}**`, async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path.endsWith("/versions/2/activate")) {
      status = "testing";
      return route.fulfill({ status: 202, json: gate("testing") });
    }
    if (path.endsWith("/versions/2/override")) {
      reason = (request.postDataJSON() as { reason: string }).reason;
      status = "overridden";
      return route.fulfill({ json: { previous_version: 1, active_version: 2 } });
    }
    if (!path.endsWith(`/admin/types/${KEY}`)) return route.continue();
    const detail = await (await route.fetch()).json();
    const [v1] = detail.versions;
    if (status === "testing" && ++polls > 1) status = "refused";
    const overridden = status === "overridden";
    detail.versions = [
      { ...v1, is_active: !overridden },
      {
        ...v1,
        id: "00000000-0000-4000-8000-000000000002",
        version: 2,
        source: null,
        is_active: overridden,
        activation: overridden ? "manual" : null,
        activated_at: overridden ? "2026-12-24T10:02:00Z" : null,
        created_at: "2026-12-24T09:00:00Z",
        gate: status ? gate(status) : null,
      },
    ];
    detail.active_version = overridden ? 2 : 1;
    return route.fulfill({ json: detail });
  });
  page.on("dialog", (dialog) => void dialog.accept());

  await signIn(page);
  await page.goto(`/invoice-types/${KEY}`);
  const v2 = page.getByTestId("version-row").filter({ hasText: "v2" });
  await v2.getByRole("button", { name: "Activate" }).click();
  // The notice (Next's route announcer is an empty alert too, so match by text).
  const notice = (text: string, role: "alert" | "status") =>
    page.getByRole(role).filter({ hasText: text });
  await expect(notice("Testing v2 on reviewed invoices…", "status")).toBeVisible();
  await expect(v2.getByRole("button", { name: "Testing…" })).toBeDisabled();

  // The page polls until the result is in.
  await expect(
    notice("v2: Not switched on: it scored lower on field accuracy, validators passed.", "alert"),
  ).toBeVisible({ timeout: 10_000 });
  const card = page.getByTestId("gate-card");
  await expect(card).toBeVisible();
  const rows = card.getByTestId("gate-check");
  await expect(rows).toHaveCount(3);
  await expect(rows.nth(0)).toContainText("Field accuracy");
  await expect(rows.nth(0)).toContainText("Failed");
  await expect(rows.nth(0)).toContainText("83.3%");
  await expect(rows.nth(0)).toContainText("−16.7 pts");
  await expect(rows.nth(1)).not.toContainText("Failed");
  await expect(rows.nth(1)).toContainText("no change");
  await expect(v2.getByTestId("gate-line")).toContainText("Not switched on");
  await card.screenshot({ path: `test-results/gate-card-${test.info().project.name}.png` });

  const override = card.getByRole("button", { name: "Activate anyway" });
  await expect(override).toBeDisabled();
  await card.getByLabel("Activate anyway").fill("Totals are fixed in v3");
  await override.click();
  await expect(
    notice("v2 is now active. Your reason is in the audit log.", "status"),
  ).toBeVisible();
  expect(reason).toBe("Totals are fixed in v3");
  await expect(v2).toContainText("Active");
  await expect(v2.getByTestId("gate-line")).toHaveText(
    "Switched on over its test: “Totals are fixed in v3”.",
  );
  await expect(card.getByRole("button", { name: "Activate anyway" })).toHaveCount(0);
});
