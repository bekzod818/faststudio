import { expect, test, type Page } from "@playwright/test";

import { expectClean, toastText, type Watch, watchSignedIn } from "./helpers";
import { SESSION } from "./sessions";

// Signed in with the saved session (sessions.ts).
test.use({ storageState: SESSION });

// examples/basic seeds stock levels keyed by (product_id, warehouse), with
// warehouse codes holding the characters a composite key escapes (ADR-0020).

async function signedIn(page: Page, path = "./"): Promise<Watch> {
  const state = await watchSignedIn(page);
  await page.goto(path);
  await expect(page).not.toHaveURL(/\/login/);
  return state;
}

/** A short unique suffix: warehouse codes are String(20). */
function unique(): string {
  return `${Date.now().toString(36)}${Math.floor(Math.random() * 1296).toString(36)}`;
}

/** Create a stock level through the API; returns its key. */
async function stock(page: Page, warehouse: string, quantity = 1): Promise<string> {
  const csrf = (await page.context().cookies()).find((c) => c.name === "faststudio_csrftoken");
  const response = await page.request.post("./api/v1/models/stock_levels/items", {
    data: { product_id: 3, warehouse, quantity },
    headers: { "x-faststudio-csrf": csrf?.value ?? "" },
  });
  expect(response.status()).toBe(201);
  return ((await response.json()) as { pk: string }).pk;
}

/** The not-found page; the browser logs the 404 it answers, and nothing else. */
async function expectNotFound(page: Page, state: Watch): Promise<void> {
  await expect(page.getByRole("heading", { name: /not found/i })).toBeVisible();
  expect(state.problems.filter((problem) => !/status of 404/.test(problem))).toEqual([]);
  state.problems.length = 0;
  await expectClean(page, state);
}

function heading(page: Page, warehouse: string, product = "Widget 01") {
  return page.getByRole("heading", {
    name: `Stock level (Product: ${product}, Warehouse: ${warehouse})`,
  });
}

test("opens records whose keys hold escapes, from the list and by URL", async ({ page }) => {
  const state = await signedIn(page, "./models/stock_levels?q=A%2F1");
  const table = page.getByRole("table", { name: "Stock levels" });
  await table.getByRole("row").filter({ hasText: "A/1" }).getByRole("link").click();
  await expect(heading(page, "A/1")).toBeVisible();
  // One path segment: "/" in the key part is escaped, then URL-encoded.
  await expect(page).toHaveURL(/\/items\/1%2CA%252F1$/);
  await page.reload();
  await expect(heading(page, "A/1")).toBeVisible();

  // A key part that is the text of an escape, and one holding a comma.
  await page.goto(`./models/stock_levels/items/${encodeURIComponent("2,x%252Fy")}`);
  await expect(heading(page, "x%2Fy", "Gadget 02")).toBeVisible();
  await page.goto(`./models/stock_levels/items/${encodeURIComponent("2,north%2Ceast")}`);
  await expect(heading(page, "north,east", "Gadget 02")).toBeVisible();
  // Not canonical (lowercase escape): not found, never another record.
  await expectClean(page, state);
  await page.goto(`./models/stock_levels/items/${encodeURIComponent("1,A%2f1")}`);
  await expectNotFound(page, state);
});

test("edits and deletes a record by its composite key", async ({ page }) => {
  const state = await signedIn(page);
  const warehouse = `e/${unique()},%`; // at most 20 characters (String(20))
  const key = await stock(page, warehouse, 5);

  await page.goto(`./models/stock_levels/items/${encodeURIComponent(key)}`);
  await expect(heading(page, warehouse, "Widget 03")).toBeVisible();
  // Key columns are set on create only.
  await expect(page.getByRole("textbox", { name: "Warehouse" })).toBeDisabled();
  await page.getByRole("textbox", { name: "Quantity" }).fill("9");
  await page.getByRole("button", { name: "Save" }).click();
  await expect(toastText(page, /saved/i)).toBeVisible();
  await page.reload();
  await expect(page.getByRole("textbox", { name: "Quantity" })).toHaveValue("9");

  await page.getByRole("button", { name: "Delete" }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Delete" }).click();
  await expect(page).toHaveURL(/\/models\/stock_levels$/);
  await expectClean(page, state);
  await page.goto(`./models/stock_levels/items/${encodeURIComponent(key)}`);
  await expectNotFound(page, state);
});

test("selects rows by composite key and deletes them in bulk", async ({ page }) => {
  const state = await signedIn(page);
  const tag = `b${unique()}`;
  const keys = [await stock(page, `${tag}/a`), await stock(page, `${tag},b`)];

  await page.goto(`./models/stock_levels?q=${tag}`);
  const table = page.getByRole("table", { name: "Stock levels" });
  await expect(table.getByRole("row")).toHaveCount(3); // header + 2
  for (const key of keys) {
    await page.getByRole("checkbox", { name: `Select stock level ${key}` }).check();
  }
  await expect(page.getByText("2 stock levels selected")).toBeVisible();
  await page.getByRole("combobox", { name: "Action" }).selectOption("Delete selected");
  await page.getByRole("button", { name: "Run" }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Delete selected" }).click();
  await expect(toastText(page, /^2 stock levels deleted\./i)).toBeVisible();
  await expect(page.getByText(/No stock levels match/)).toBeVisible();
  await expectClean(page, state);
});
