import { readFile } from "node:fs/promises";

import { expect, test, type Page } from "@playwright/test";

import { expectClean, watchSignedIn } from "./helpers";
import { SESSION } from "./sessions";

// Signed in with the saved session (sessions.ts). Relation and range list
// filters (ADR-0032) on examples/basic. Seeded products (db.py): product i
// costs 5i + 0.99, is Hardware when i is odd and was created at midnight UTC
// on 2026-01-01 + i days. The browser runs in Tashkent (UTC+5, no DST), so
// the SPA sends +05:00 offsets and product i was created at 05:00 local time.
test.use({ storageState: SESSION, timezoneId: "Asia/Tashkent" });

function rows(page: Page, name: string) {
  return page.getByRole("table", { name }).locator("tbody tr");
}

async function firstColumn(page: Page, name: string): Promise<string[]> {
  return (await rows(page, name).locator("td:first-child").allTextContents()).map((t) => t.trim());
}

test("filters by a category, a price range and a created-at range; reload, back and export keep them", async ({
  page,
}) => {
  const state = await watchSignedIn(page);
  await page.goto("./models/products");
  await expect(page.getByText("Showing 1–10 of 30")).toBeVisible();

  // Relation: the category picker lists the target's records.
  const category = page.getByRole("combobox", { name: "Category" });
  await category.click();
  await page.getByRole("option", { name: "Hardware" }).click();
  await expect(page).toHaveURL(/filter%5Bcategory_id%5D=1(&|$)/);
  await expect(page.getByText("Showing 1–10 of 15")).toBeVisible();

  // Number range: 20 <= 5i + 0.99 <= 60 and odd: 5, 7, 9, 11.
  const price = page.getByRole("group", { name: "Price" });
  await price.getByLabel("From").fill("20");
  await price.getByLabel("To").fill("60");
  await price.getByRole("button", { name: "Apply Price" }).click();
  await expect(rows(page, "Products")).toHaveCount(4);
  expect(await firstColumn(page, "Products")).toEqual(["5", "7", "9", "11"]);

  // Datetime range, local time: 2026-01-06 05:00 to 2026-01-10 05:00 keeps 5, 7, 9
  // (the "to" minute is inclusive: 05:00:59.999999+05:00).
  const created = page.getByRole("group", { name: "Created at" });
  await created.getByLabel("From").fill("2026-01-06T05:00");
  await created.getByLabel("To").fill("2026-01-10T05:00");
  await created.getByLabel("To").press("Enter");
  await expect(rows(page, "Products")).toHaveCount(3);
  expect(await firstColumn(page, "Products")).toEqual(["5", "7", "9"]);
  expect(page.url()).toContain("2026-01-06T05%3A00%2B05%3A00");
  expect(page.url()).toContain("2026-01-10T05%3A00%3A59.999999%2B05%3A00");

  // A reload restores every control from the URL; the category is labelled
  // with one lookup of its key.
  await page.reload();
  await expect(rows(page, "Products")).toHaveCount(3);
  await expect(page.getByRole("combobox", { name: "Category" })).toHaveValue("Hardware");
  await expect(price.getByLabel("From")).toHaveValue("20");
  await expect(price.getByLabel("To")).toHaveValue("60");
  await expect(created.getByLabel("From")).toHaveValue("2026-01-06T05:00");
  await expect(created.getByLabel("To")).toHaveValue("2026-01-10T05:00");

  // The export link carries the same filters.
  const link = page.getByRole("link", { name: "Export CSV" });
  const href = new URL((await link.getAttribute("href")) ?? "", page.url());
  expect(href.searchParams.get("filter[category_id]")).toBe("1");
  expect(href.searchParams.get("filter[price][gte]")).toBe("20");
  expect(href.searchParams.get("filter[created_at][lte]")).toBe("2026-01-10T05:00:59.999999+05:00");
  const [download] = await Promise.all([page.waitForEvent("download"), link.click()]);
  const csv = (await readFile(await download.path(), "utf8")).slice(1); // BOM
  const ids = csv
    .trim()
    .split("\r\n")
    .slice(1)
    .map((line) => line.split(",")[0]);
  expect(ids).toEqual(["5", "7", "9"]);

  // Back undoes the last filter; forward applies it again.
  await page.goBack();
  await expect(rows(page, "Products")).toHaveCount(4);
  await expect(created.getByLabel("From")).toHaveValue("");
  await page.goForward();
  await expect(rows(page, "Products")).toHaveCount(3);
  await expect(created.getByLabel("From")).toHaveValue("2026-01-06T05:00");

  // One button clears every filter and keeps focus with the filters.
  await page.getByRole("button", { name: "Clear filters" }).click();
  await expect(page.getByText("Showing 1–10 of 30")).toBeVisible();
  await expect(page.getByRole("combobox", { name: "Category" })).toHaveValue("");
  await expect(page.getByRole("group", { name: "Filters" })).toBeFocused();
  await expectClean(page, state);
});

test("refuses a from after its to before sending anything", async ({ page }) => {
  const state = await watchSignedIn(page);
  await page.goto("./models/products");
  await expect(page.getByText("Showing 1–10 of 30")).toBeVisible();
  const price = page.getByRole("group", { name: "Price" });
  await price.getByLabel("From").fill("60");
  await price.getByLabel("To").fill("20");
  await price.getByRole("button", { name: "Apply Price" }).click();
  await expect(price.getByRole("alert")).toHaveText("“From” must not be after “To”.");
  await expect(price.getByLabel("From")).toBeFocused();
  await expect(price.getByLabel("From")).toHaveAttribute("aria-invalid", "true");
  expect(new URL(page.url()).search).toBe("");
  await expectClean(page, state);
});

test("filters tasks by a due-date range", async ({ page }) => {
  const state = await watchSignedIn(page);
  await page.goto("./models/tasks");
  await expect(page.getByRole("table", { name: "Tasks" })).toBeVisible();
  // Seeded: "Restock widgets" is due 2026-02-01, "Review book prices" 2026-03-01.
  const due = page.getByRole("group", { name: "Due" });
  await due.getByLabel("From").fill("2026-02-15");
  await due.getByLabel("To").fill("2026-06-30");
  await due.getByRole("button", { name: "Apply Due" }).click();
  await expect(page).toHaveURL(/filter%5Bdue%5D%5Bgte%5D=2026-02-15/);
  const table = page.getByRole("table", { name: "Tasks" });
  await expect(table.getByText("Review book prices")).toBeVisible();
  await expect(table.getByText("Restock widgets")).toHaveCount(0);
  await page.reload();
  await expect(due.getByLabel("From")).toHaveValue("2026-02-15");
  await expect(table.getByText("Review book prices")).toBeVisible();
  await expect(table.getByText("Restock widgets")).toHaveCount(0);
  await expectClean(page, state);
});
