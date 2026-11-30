import { type Browser, expect, type Page, test } from "@playwright/test";

import { RBAC_PORT } from "./ports";

import { expectClean, signIn, toastText, watch, type Watch } from "./helpers";

// Runs against examples/rbac (contrib.auth). A superuser builds a view-only
// group and a user in it; that user then gets a read-only admin, and the
// server refuses writes crafted outside the UI.
const ORIGIN = `http://127.0.0.1:${RBAC_PORT}`;
test.use({ baseURL: `${ORIGIN}/admin/` });

const READER_PASSWORD = "e2e reader passphrase 4175";

async function pick(page: Page, field: string, option: string): Promise<void> {
  const box = page.getByRole("combobox", { name: field });
  await box.fill(option);
  await page.getByRole("option", { name: option, exact: true }).click();
  await box.press("Escape");
  await expect(page.getByRole("list", { name: `Selected ${field}` })).toContainText(option);
}

async function readerPage(browser: Browser, username: string): Promise<[Page, Watch]> {
  const context = await browser.newContext({ baseURL: `${ORIGIN}/admin/` });
  const page = await context.newPage();
  const state = await watch(page);
  await page.goto("./");
  await page.getByLabel("Username").fill(username);
  await page.getByLabel("Password").fill(READER_PASSWORD);
  state.signedIn = true;
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page).not.toHaveURL(/\/login/);
  return [page, state];
}

test("a view-only group gives a read-only admin", async ({ page, browser }) => {
  const reader = `reader-${String(Date.now())}`;
  const state = await watch(page);
  await page.goto("./models/faststudio_group/new");
  await signIn(page, state);
  await expect(page).not.toHaveURL(/\/login/);

  // Superuser: a group holding only "articles.view".
  const group = `Readers ${reader}`;
  await page.getByLabel(/Name/).fill(group);
  await pick(page, "Permissions", "articles.view");
  await page.getByRole("button", { name: "Create group" }).click();
  await expect(toastText(page, "Group created.")).toBeVisible();

  // A user in that group ("Is superuser" stays off), then its password.
  await page.goto("./models/faststudio_user/new");
  await page.getByLabel(/Username/).fill(reader);
  await pick(page, "Groups", group);
  await expect(page.getByLabel("Is superuser")).not.toBeChecked();
  await page.getByRole("button", { name: "Create user" }).click();
  await expect(toastText(page, "User created.")).toBeVisible();
  await page.getByRole("button", { name: "Set password" }).click();
  const dialog = page.getByRole("dialog");
  await dialog.getByLabel("New password", { exact: true }).fill(READER_PASSWORD);
  await dialog.getByLabel("Confirm new password").fill(READER_PASSWORD);
  await dialog.getByRole("button", { name: "Set password" }).click();
  await expect(toastText(page, /Password set for/)).toBeVisible();
  await expectClean(page, state);

  // The reader, in a separate browser context.
  const [readerTab, readerState] = await readerPage(browser, reader);
  const nav = readerTab.getByRole("navigation");
  await expect(nav.getByRole("link")).toHaveText(["Articles"]);
  await readerTab.goto("./models/articles");
  await expect(readerTab.getByRole("heading", { name: "Articles" })).toBeVisible();
  await expect(readerTab.getByRole("link", { name: /^Add / })).toHaveCount(0);
  await readerTab.goto("./models/articles/items/1");
  await expect(readerTab.getByText("Editing articles is disabled.")).toBeVisible();
  await expect(readerTab.getByLabel(/Title/)).toBeDisabled();
  await expect(readerTab.getByRole("button", { name: "Delete" })).toHaveCount(0);
  await expect(readerTab.getByRole("button", { name: /^Save/ })).toHaveCount(0);

  // The server is the boundary: writes crafted outside the UI are refused.
  const csrf = (await readerTab.context().cookies()).find((c) => c.name === "faststudio_csrftoken");
  const headers = { "x-faststudio-csrf": csrf?.value ?? "" };
  const edit = await readerTab.request.patch("./api/v1/models/articles/items/1", {
    data: { title: "changed by a reader" },
    headers,
  });
  const create = await readerTab.request.post("./api/v1/models/articles/items", {
    data: { title: "new" },
    headers,
  });
  const remove = await readerTab.request.delete("./api/v1/models/articles/items/1", { headers });
  const users = await readerTab.request.get("./api/v1/models/faststudio_user/items");
  // Refused by authorization ("forbidden"), not by the CSRF check.
  for (const response of [edit, create, remove, users]) {
    expect(response.status()).toBe(403);
    expect(((await response.json()) as { error: { code: string } }).error.code).toBe("forbidden");
  }
  await expectClean(readerTab, readerState);
  await readerTab.context().close();
});
