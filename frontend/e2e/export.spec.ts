import { readFile } from "node:fs/promises";

import { expect, test, type Download, type Page } from "@playwright/test";

import { expectClean, signIn, watch } from "./helpers";

// examples/basic exports products (can_export, export_fields); its server
// runs with the `excel` extra installed (a dev dependency).

async function download(page: Page, name: string): Promise<Download> {
  const [file] = await Promise.all([
    page.waitForEvent("download"),
    page.getByRole("link", { name }).click(),
  ]);
  return file;
}

test("exports the filtered, sorted list as CSV and Excel", async ({ page }) => {
  const state = await watch(page);
  await page.goto("./models/products?filter[in_stock]=false&ordering=-price");
  await signIn(page, state);
  await expect(page.getByRole("table", { name: "Products" })).toBeVisible();
  const counted = await page.getByText(/^\d+ records$/).textContent();
  const total = Number(counted?.split(" ")[0]);
  expect(total).toBeGreaterThan(0);

  const csv = await download(page, "Export CSV");
  expect(csv.suggestedFilename()).toMatch(/^products-\d{4}-\d{2}-\d{2}\.csv$/);
  const text = await readFile(await csv.path(), "utf8");
  expect(text.startsWith("﻿")).toBe(true);
  const lines = text.slice(1).trimEnd().split("\r\n");
  expect(lines[0]).toBe("ID,SKU,Name,Price,In stock,Category,Category (label)");
  // Every row of the view, not just the page shown, in the list's order.
  expect(lines).toHaveLength(total + 1);
  const prices = lines.slice(1).map((line) => Number(line.split(",")[3]));
  expect(prices).toEqual([...prices].sort((a, b) => b - a));
  expect(lines.slice(1).every((line) => line.split(",")[4] === "false")).toBe(true);

  const xlsx = await download(page, "Export Excel");
  expect(xlsx.suggestedFilename()).toMatch(/^products-\d{4}-\d{2}-\d{2}\.xlsx$/);
  const zip = await readFile(await xlsx.path());
  expect(zip.subarray(0, 2).toString("latin1")).toBe("PK"); // an xlsx is a zip
  await expectClean(page, state);
});

test("models without export show no export buttons", async ({ page }) => {
  const state = await watch(page);
  await page.goto("./models/tags");
  await signIn(page, state);
  await expect(page.getByRole("table", { name: "Tags" })).toBeVisible();
  await expect(page.getByRole("group", { name: /^Export/ })).toHaveCount(0);
  await expectClean(page, state);
});
