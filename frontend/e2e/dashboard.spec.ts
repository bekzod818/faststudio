import { expect, test } from "@playwright/test";

import { expectClean, watchSignedIn } from "./helpers";
import { DASHBOARD_SESSION } from "./sessions";
import { DASHBOARD_PORT } from "./ports";

// examples/basic declares dashboard widgets (ADR-0024) over its deterministic
// demo products: 30 products, 20 in stock, an average price of 78.49,
// 15 per category. Charts are SVG drawn under the production CSP.
// Its own examples/basic (DASHBOARD_PORT), so other specs' writes never
// change the numbers; signed in with its saved session (sessions.ts).
test.use({
  baseURL: `http://127.0.0.1:${DASHBOARD_PORT}/admin/`,
  storageState: DASHBOARD_SESSION,
});

test("dashboard widgets render, charts toggle to tables, records link", async ({ page }) => {
  const state = await watchSignedIn(page);
  await page.goto("./");
  await expect(page.getByRole("heading", { level: 1, name: "Dashboard" })).toBeVisible();

  await test.step("metrics", async () => {
    const products = page.getByRole("region", { name: "Products", exact: true });
    await expect(products.getByText("30", { exact: true })).toBeVisible();
    await expect(
      page.getByRole("region", { name: "In stock" }).getByText("20", { exact: true }),
    ).toBeVisible();
    await expect(
      page.getByRole("region", { name: "Average price" }).getByText("78.49", { exact: true }),
    ).toBeVisible();
  });

  await test.step("charts are summarised images without style attributes", async () => {
    const byCategory = page.getByRole("region", { name: "Products by category" });
    await expect(byCategory.getByRole("img")).toHaveAttribute(
      "aria-label",
      /^Bar chart of Count by .+, 2 points\. Every value is 15\.$/,
    );
    await expect(byCategory.locator("[data-bar]")).toHaveCount(2);
    const perMonth = page.getByRole("region", { name: "Products added per month" });
    await expect(perMonth.getByRole("img")).toHaveAttribute("aria-label", /^Line chart of Count/);
    await expect(perMonth.locator("[data-marker]")).toHaveCount(36);
    await expect(page.getByRole("main").locator("svg [style]")).toHaveCount(0);
    // The model grid is still there, below the widgets.
    await expect(page.getByRole("main").getByRole("link", { name: "Categories" })).toBeVisible();
  });

  await test.step("a chart shows its data as a table, from the keyboard", async () => {
    const byStatus = page.getByRole("region", { name: "Products by status" });
    const toggle = byStatus.getByRole("button", { name: "Show as table" });
    await expect(toggle).toHaveAttribute("aria-pressed", "false");
    await toggle.focus();
    await page.keyboard.press("Enter");
    await expect(toggle).toHaveAttribute("aria-pressed", "true");
    const table = byStatus.getByRole("table", { name: "Products by status" });
    await expect(table.getByRole("row")).toHaveCount(5); // header + 4 groups
    await expect(table.getByRole("row", { name: "(none) 7" })).toBeVisible();
    await expect(byStatus.getByRole("img")).toHaveCount(0);
    await page.keyboard.press("Space");
    await expect(byStatus.getByRole("img")).toBeVisible();
  });

  await test.step("a recent record links to its page", async () => {
    const latest = page.getByRole("region", { name: "Latest products" });
    const table = latest.getByRole("table", { name: "Latest products" });
    await expect(table.getByRole("row")).toHaveCount(6); // header + 5 records
    await table.getByRole("link", { name: "Gadget 30" }).click();
    await expect(page).toHaveURL(/\/admin\/models\/products\/items\/30$/);
    await expect(page.getByRole("heading", { level: 1, name: "Product 30" })).toBeVisible();
    await expect(page.getByLabel("Name")).toHaveValue("Gadget 30");
  });

  await expectClean(page, state);
});
