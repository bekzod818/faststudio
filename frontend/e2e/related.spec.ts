import { expect, test, type Page } from "@playwright/test";

import { expectClean, toastText, USERNAME, type Watch, watchSignedIn } from "./helpers";
import { SESSION } from "./sessions";

// Signed in with the saved session (sessions.ts).
test.use({ storageState: SESSION });

// examples/basic declares related panels (ADR-0021): categories → products,
// products → stock levels, tasks → task assignments (an association object
// with a role column).

async function signedIn(page: Page, path = "./"): Promise<Watch> {
  const state = await watchSignedIn(page);
  await page.goto(path);
  await expect(page).not.toHaveURL(/\/login/);
  return state;
}

function unique(): string {
  return `${Date.now().toString(36)}${Math.floor(Math.random() * 1296).toString(36)}`;
}

async function csrf(page: Page): Promise<string> {
  const cookie = (await page.context().cookies()).find((c) => c.name === "faststudio_csrftoken");
  return cookie?.value ?? "";
}

test("pages and searches a category's products", async ({ page }) => {
  const state = await signedIn(page, "./models/categories/items/2");
  await expect(page.getByRole("heading", { name: "Category 2" })).toBeVisible();
  const panel = page.getByRole("region", { name: "Products" });
  const table = panel.getByRole("table", { name: "Products" });
  // Seeded: every even product is a book; ten rows per panel page.
  await expect(table.getByRole("row")).toHaveCount(11);
  await expect(panel.getByRole("navigation", { name: "Products pages" })).toContainText(
    "Showing 1–10 of",
  );
  await panel.getByRole("button", { name: "Next page" }).click();
  await expect(panel.getByRole("navigation", { name: "Products pages" })).toContainText(
    "Showing 11–",
  );

  await panel.getByRole("searchbox").fill("Gadget 04");
  await expect(table.getByRole("row")).toHaveCount(2);
  await table.getByRole("link", { name: "4" }).click();
  await expect(page).toHaveURL(/\/models\/products\/items\/4$/);
  await expect(page.getByRole("combobox", { name: "Category" })).toHaveValue("Books");
  await expectClean(page, state);
});

test("adds a stock level from its product, then returns to it", async ({ page }) => {
  const state = await signedIn(page, "./models/products/items/5");
  const panel = page.getByRole("region", { name: "Stock levels" });
  await panel.getByRole("link", { name: "Add stock level" }).click();
  await expect(page).toHaveURL(
    /\/models\/stock_levels\/new\?related_to=products\.stock_levels&parent=5$/,
  );
  await expect(page.getByRole("heading", { name: "Add stock level" })).toBeVisible();
  // The parent is fixed and named; the back link returns to it.
  const product = page.getByRole("combobox", { name: "Product" });
  await expect(product).toBeDisabled();
  await expect(product).toHaveValue("Product 5");
  await expect(page.getByRole("link", { name: "Product 5" })).toHaveAttribute(
    "href",
    /\/models\/products\/items\/5$/,
  );

  const warehouse = `p/${unique()}`;
  await page.getByRole("textbox", { name: "Warehouse" }).fill(warehouse);
  await page.getByRole("textbox", { name: "Quantity" }).fill("6");
  await page.getByRole("button", { name: "Create stock level" }).click();
  await expect(toastText(page, /created/i)).toBeVisible();
  await expect(page).toHaveURL(/\/models\/products\/items\/5$/);
  // The panel refetched: the new row is there.
  await panel.getByRole("searchbox").fill(warehouse);
  const row = panel.getByRole("row").filter({ hasText: warehouse });
  await expect(row).toContainText("6");
  await expectClean(page, state);
});

test("assigns a user to a task with a role, and edits it from the panel", async ({ page }) => {
  const state = await signedIn(page);
  const created = await page.request.post("./api/v1/models/tasks/items", {
    data: { title: `Assign ${unique()}` },
    headers: { "x-faststudio-csrf": await csrf(page) },
  });
  expect(created.status()).toBe(201);
  const task = ((await created.json()) as { pk: string }).pk;

  await page.goto(`./models/tasks/items/${task}`);
  const panel = page.getByRole("region", { name: "Task assignments" });
  await expect(panel).toContainText("No task assignments yet.");
  await panel.getByRole("link", { name: "Add task assignment" }).click();
  await expect(page.getByRole("combobox", { name: "Task" })).toBeDisabled();
  const user = page.getByRole("combobox", { name: "User" });
  await user.fill(USERNAME);
  await page.getByRole("option", { name: USERNAME }).click();
  await page.getByLabel("Role").selectOption("REVIEWER");
  await page.getByRole("button", { name: "Create task assignment" }).click();
  await expect(page).toHaveURL(new RegExp(`/models/tasks/items/${task}$`));

  const row = panel.getByRole("row").filter({ hasText: USERNAME });
  await expect(row).toContainText(/reviewer/i);
  // Rows open the child's own record page: edits use the child's checks.
  await row.getByRole("link").click();
  await expect(page).toHaveURL(/\/models\/task_assignments\/items\//);
  await page.getByLabel("Role").selectOption("WATCHER");
  await page.getByRole("button", { name: "Save changes" }).click();
  await expect(toastText(page, /saved/i)).toBeVisible();
  await page.goto(`./models/tasks/items/${task}`);
  await expect(panel.getByRole("row").filter({ hasText: USERNAME })).toContainText(/watcher/i);
  await expectClean(page, state);
});
