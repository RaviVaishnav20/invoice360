import { expect, type Locator, type Page } from "@playwright/test";

/**
 * Where a list's filter fields are (S-35.8): in line on wider screens, and on a phone in the panel
 * the "Filters" button opens, which this opens if it isn't already.
 */
export async function filterFields(page: Page): Promise<Locator> {
  await page.locator("html[data-hydrated]").waitFor({ state: "attached" });
  const button = page.locator('main [data-testid="filters-button"]');
  const panel = page.getByRole("dialog", { name: "Filters" });
  await expect(page.getByRole("search")).toBeVisible();
  if (!(await button.isVisible())) return page.getByRole("search");
  await expect(async () => {
    if (!(await panel.isVisible())) await button.click();
    await expect(panel).toBeVisible({ timeout: 1_000 });
  }).toPass();
  return panel;
}

/** Closes the phone's filter panel, if it is open, to reach the list behind it. */
export async function closeFilters(page: Page): Promise<void> {
  const panel = page.getByRole("dialog", { name: "Filters" });
  if (await panel.isVisible()) {
    await panel.getByRole("button", { name: "Done" }).click();
    await expect(panel).toHaveCount(0);
  }
}
