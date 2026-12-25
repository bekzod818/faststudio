import { expect, type Page, test } from "@playwright/test";

import { DEMO_PASSWORD, DEMO_USERNAME } from "../playwright.demo.config";

// The README demo: sign in, search the articles, publish a draft with an
// action, and read the audit log. Pauses keep each step readable in the GIF.
const pause = (page: Page, ms = 900) => page.waitForTimeout(ms);

test("README demo of examples/rbac", async ({ page }) => {
  await page.goto("./");
  // The recording starts with the page; the GIF skips its first moments
  // (START in scripts/record_demo_gif.py), so the form shows before typing.
  await expect(page.getByLabel("Username")).toBeVisible();
  await pause(page, 700);
  await page.getByLabel("Username").pressSequentially(DEMO_USERNAME, { delay: 70 });
  await page.getByLabel("Password").fill(DEMO_PASSWORD);
  await pause(page, 400);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page).not.toHaveURL(/\/login/);
  await pause(page);

  await page.getByRole("navigation").getByRole("link", { name: "Articles" }).click();
  const table = page.getByRole("table", { name: "Articles" });
  await expect(table).toContainText("Draft: release notes");
  await pause(page);

  await page
    .getByRole("searchbox", { name: "Search articles" })
    .pressSequentially("release", { delay: 90 });
  await expect(table.getByRole("row")).toHaveCount(2); // header + the draft
  await pause(page);

  await table.getByRole("checkbox", { name: /^Select article / }).check();
  await page.getByRole("combobox", { name: "Action" }).selectOption("Publish");
  await pause(page, 500);
  await page.getByRole("button", { name: "Run" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("Publish now? Readers will see it.");
  await pause(page, 700);
  await dialog.getByRole("button", { name: "Publish" }).click();
  await expect(table.getByText("Yes", { exact: true })).toHaveCount(1);
  await pause(page, 1200);

  await page.getByRole("navigation").getByRole("link", { name: /Audit/ }).click();
  await expect(page.getByRole("table")).toContainText("publish");
  await pause(page, 1800);
});
