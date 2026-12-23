import { expect, test } from "@playwright/test";

import { expectClean, signIn, toastText, watch } from "./helpers";
import { SYNC_PORT } from "./ports";

// Runs against examples/sync: the admin on the host app's sync SQLAlchemy
// engine (ADR-0027), sharing it with the app's own `GET /api/books`.
// One test, one sign-in (the server's login budget is per client).
const ORIGIN = `http://127.0.0.1:${SYNC_PORT}`;
test.use({ baseURL: `${ORIGIN}/admin/` });

interface HostBook {
  title: string;
  author: string;
}

test("lists, creates and edits records on a sync engine", async ({ page }) => {
  const state = await watch(page);
  await page.goto("./models/books");
  await signIn(page, state);
  await expect(page).not.toHaveURL(/\/login/);

  // The demo data, read through FastStudio's wrapper over the sync engine.
  await expect(page.getByRole("heading", { name: "Books" })).toBeVisible();
  const table = page.getByRole("table", { name: "Books" });
  await expect(table).toContainText("A Wizard of Earthsea");
  await expect(table).toContainText("Dune Messiah");

  // Create a book: a foreign key, an enum, a date and a bool.
  const title = `Poems ${String(Date.now())}`;
  await page.goto("./models/books/new");
  await page.getByLabel("Title").fill(title);
  const author = page.getByRole("combobox", { name: "Author" });
  await author.fill("Oliv");
  await page.getByRole("option", { name: "Mary Oliver" }).click();
  await expect(author).toHaveValue("Mary Oliver");
  await page.getByLabel("Genre").selectOption({ label: "Poetry" });
  await page.getByLabel("Published on").fill("2004-09-01");
  await page.getByRole("button", { name: "Create book" }).click();
  await expect(page).toHaveURL(/\/models\/books\/items\/\d+$/);
  await expect(toastText(page, "Book created.")).toBeVisible();
  await expect(page.getByLabel("In print")).toBeChecked(); // the column default

  // Edit it.
  await page.getByLabel("In print").uncheck();
  await page.getByLabel("Published on").fill("2004-10-01");
  await page.getByRole("button", { name: "Save changes" }).click();
  await expect(toastText(page, "Changes saved.")).toBeVisible();
  await page.reload();
  await expect(page.getByLabel("In print")).not.toBeChecked();
  await expect(page.getByLabel("Published on")).toHaveValue("2004-10-01");

  // The host app's own sync endpoint sees it: one engine, one pool.
  const response = await page.request.get(`${ORIGIN}/api/books`);
  expect(response.status()).toBe(200);
  const books = (await response.json()) as HostBook[];
  expect(books.find((book) => book.title === title)?.author).toBe("Mary Oliver");
  await expectClean(page, state);
});
