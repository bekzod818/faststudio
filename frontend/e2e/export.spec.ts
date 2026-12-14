import { readFile } from "node:fs/promises";

import { expect, test, type Download, type Page } from "@playwright/test";

import { expectClean, watchSignedIn } from "./helpers";
import { SESSION } from "./sessions";

// Signed in with the saved session (sessions.ts).
test.use({ storageState: SESSION });

// examples/basic exports products (can_export, export_fields); its server
// runs with the `excel` extra installed (a dev dependency).

/** Rows of an RFC 4180 CSV text (quoted fields may hold commas, quotes and newlines). */
function parseCsv(text: string): string[][] {
  const rows: string[][] = [];
  let row: string[] = [];
  let field = "";
  let quoted = false;
  for (let i = 0; i < text.length; i++) {
    const char = text[i];
    if (quoted) {
      if (char === '"' && text[i + 1] === '"') {
        field += '"';
        i++;
      } else if (char === '"') quoted = false;
      else field += char;
    } else if (char === '"') quoted = true;
    else if (char === ",") {
      row.push(field);
      field = "";
    } else if (char === "\r" && text[i + 1] === "\n") {
      row.push(field);
      rows.push(row);
      row = [];
      field = "";
      i++;
    } else field += char;
  }
  if (field !== "" || row.length > 0) rows.push([...row, field]);
  return rows;
}

async function download(page: Page, name: string): Promise<Download> {
  const [file] = await Promise.all([
    page.waitForEvent("download"),
    page.getByRole("link", { name }).click(),
  ]);
  return file;
}

test("exports the filtered, sorted list as CSV and Excel", async ({ page }) => {
  const state = await watchSignedIn(page);
  await page.goto("./models/products?filter[in_stock]=false&ordering=-price");
  await expect(page.getByRole("table", { name: "Products" })).toBeVisible();
  const counted = await page.getByText(/^\d+ records$/).textContent();
  const total = Number(counted?.split(" ")[0]);
  expect(total).toBeGreaterThan(0);

  const csv = await download(page, "Export CSV");
  expect(csv.suggestedFilename()).toMatch(/^products-\d{4}-\d{2}-\d{2}\.csv$/);
  const text = await readFile(await csv.path(), "utf8");
  expect(text.startsWith("﻿")).toBe(true);
  const [header, ...rows] = parseCsv(text.slice(1));
  expect(header).toEqual([
    "ID",
    "SKU",
    "Name",
    "Price",
    "In stock",
    "Category",
    "Category (label)",
  ]);
  // Every row of the view, not just the page shown, in the list's order.
  expect(rows).toHaveLength(total);
  const prices = rows.map((row) => Number(row[3]));
  expect(prices).toEqual([...prices].sort((a, b) => b - a));
  expect(rows.every((row) => row[4] === "false")).toBe(true);

  const xlsx = await download(page, "Export Excel");
  expect(xlsx.suggestedFilename()).toMatch(/^products-\d{4}-\d{2}-\d{2}\.xlsx$/);
  const zip = await readFile(await xlsx.path());
  expect(zip.subarray(0, 2).toString("latin1")).toBe("PK"); // an xlsx is a zip
  await expectClean(page, state);
});

test("models without export show no export buttons", async ({ page }) => {
  const state = await watchSignedIn(page);
  await page.goto("./models/tags");
  await expect(page.getByRole("table", { name: "Tags" })).toBeVisible();
  await expect(page.getByRole("group", { name: /^Export/ })).toHaveCount(0);
  await expectClean(page, state);
});
