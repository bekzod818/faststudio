import { expect, test } from "@playwright/test";

import { WIDGETS_PORT } from "./ports";

import { expectClean, signIn, watch } from "./helpers";

// tests/e2e/widgets_server.py: widget hints and the TIME adapter under the
// production CSP (ADR-0019 B3). Shop 1 has safe values, shop 2 hostile ones.
test.use({ baseURL: `http://127.0.0.1:${WIDGETS_PORT}/admin/` });

test("links and swatches render only for safe values, under the CSP", async ({ page }) => {
  const state = await watch(page);
  await page.goto("./models/shops");
  await signIn(page, state);
  const table = page.getByRole("table", { name: "Shops" });
  await expect(table.getByRole("link", { name: "https://example.com/a" })).toHaveAttribute(
    "href",
    "https://example.com/a",
  );
  await expect(table.getByRole("link", { name: "ann@example.com" })).toHaveAttribute(
    "href",
    "mailto:ann@example.com",
  );
  await expect(table.getByTestId("color-swatch")).toHaveCount(1);
  await expect(table.getByTestId("color-swatch")).toHaveCSS(
    "background-color",
    "rgb(18, 171, 159)",
  );
  // Hostile values stay text.
  await expect(table.getByText("javascript:alert(1)")).toBeVisible();
  await expect(table.locator('a[href^="javascript"]')).toHaveCount(0);
  await expect(table.getByText("red;background:url(x)")).toBeVisible();
  await expect(table.getByText("09:30:00")).toBeVisible();
  await expectClean(page, state); // no CSP violation from the swatch's style
});

test("time and widget inputs edit values", async ({ page }) => {
  const state = await watch(page);
  await page.goto("./models/shops/items/1");
  await signIn(page, state);
  const opens = page.getByLabel("Opens");
  await expect(opens).toHaveAttribute("type", "time");
  await opens.fill("10:15:00");
  await expect(page.getByRole("link", { name: "Open link" })).toHaveAttribute(
    "href",
    "https://example.com/a",
  );
  await page.getByLabel("Site").fill("javascript:alert(2)");
  await expect(page.getByRole("link", { name: "Open link" })).toHaveCount(0);
  await page.getByLabel("Site").fill("https://example.org/");
  await page.getByRole("button", { name: "Save changes" }).click();
  await expect(page.getByText("Changes saved.").first()).toBeVisible();
  await page.goto("./models/shops");
  await expect(page.getByRole("table", { name: "Shops" }).getByText("10:15:00")).toBeVisible();
  await expectClean(page, state);
});
