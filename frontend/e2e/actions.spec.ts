import { expect, type Page, test } from "@playwright/test";

import { RBAC_PORT } from "./ports";

import { expectClean, signIn, toastText, watch } from "./helpers";

// Runs against examples/rbac, whose articles have a "Publish" action (needs
// "articles.publish") and the built-in "Delete selected" (ADR-0015).
const ORIGIN = `http://127.0.0.1:${RBAC_PORT}`;
test.use({ baseURL: `${ORIGIN}/admin/` });

/** Create draft articles through the API; returns their keys. */
async function drafts(page: Page, titles: string[]): Promise<string[]> {
  const csrf = (await page.context().cookies()).find((c) => c.name === "faststudio_csrftoken");
  const keys: string[] = [];
  for (const title of titles) {
    const response = await page.request.post("./api/v1/models/articles/items", {
      data: { title, body: `Body of ${title}.` },
      headers: { "x-faststudio-csrf": csrf?.value ?? "" },
    });
    expect(response.status()).toBe(201);
    keys.push(((await response.json()) as { pk: string }).pk);
  }
  return keys;
}

async function signedIn(page: Page) {
  const state = await watch(page);
  await page.goto("./");
  await signIn(page, state);
  await expect(page).not.toHaveURL(/\/login/);
  return state;
}

test("publish selected articles from the list", async ({ page }) => {
  const state = await signedIn(page);
  const tag = `bulk-${String(Date.now())}`;
  const [first, second] = await drafts(page, [`${tag} one`, `${tag} two`]);

  await page.goto(`./models/articles?q=${tag}`);
  const table = page.getByRole("table", { name: "Articles" });
  await expect(table.getByRole("row")).toHaveCount(3); // header + 2
  await expect(table.getByText("No", { exact: true })).toHaveCount(2); // both unpublished
  await page.getByRole("checkbox", { name: `Select article ${first}` }).check();
  await page.getByRole("checkbox", { name: `Select article ${second}` }).check();
  await expect(page.getByText("2 articles selected")).toBeVisible();

  await page.getByRole("combobox", { name: "Action" }).selectOption("Publish");
  await page.getByRole("button", { name: "Run" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("Publish now? Readers will see it.");
  await dialog.getByRole("button", { name: "Publish" }).click();

  await expect(toastText(page, "2 articles published.")).toBeVisible();
  await expect(table.getByText("Yes", { exact: true })).toHaveCount(2);
  await expect(page.getByText("Select rows to run an action.")).toBeVisible();
  await expectClean(page, state);
});

test("delete selected asks first, then removes the rows", async ({ page }) => {
  const state = await signedIn(page);
  const tag = `delete-${String(Date.now())}`;
  const [key] = await drafts(page, [`${tag} gone`]);

  await page.goto(`./models/articles?q=${tag}`);
  await page.getByRole("checkbox", { name: `Select article ${key}` }).check();
  await page.getByRole("combobox", { name: "Action" }).selectOption("Delete selected");
  await page.getByRole("button", { name: "Run" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("This cannot be undone.");
  await dialog.getByRole("button", { name: "Cancel" }).click();
  await expect(page.getByRole("table", { name: "Articles" }).getByRole("row")).toHaveCount(2);

  await page.getByRole("button", { name: "Run" }).click();
  await dialog.getByRole("button", { name: "Delete selected" }).click();
  await expect(toastText(page, /^1 article deleted\./i)).toBeVisible();
  await expect(page.getByText(/No articles match/)).toBeVisible();
  await expectClean(page, state);
});

test("publish one article from its page", async ({ page }) => {
  const state = await signedIn(page);
  const [key] = await drafts(page, [`row-${String(Date.now())}`]);

  await page.goto(`./models/articles/items/${key}`);
  await expect(page.getByLabel("Published")).not.toBeChecked();
  const toolbar = page.getByRole("toolbar", { name: "Actions" });
  await expect(toolbar.getByRole("button")).toHaveText(["Publish"]); // bulk-only actions stay off
  await toolbar.getByRole("button", { name: "Publish" }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Publish" }).click();

  await expect(toastText(page, "1 article published.")).toBeVisible();
  await expect(page.getByLabel("Published")).toBeChecked();
  await expectClean(page, state);
});
