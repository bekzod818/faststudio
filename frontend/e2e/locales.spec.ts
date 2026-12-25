import { expect, test } from "@playwright/test";

import { LOCALES_PORT } from "./ports";

import { PASSWORD, USERNAME, expectClean, signIn, watch } from "./helpers";

// tests/e2e/locales_server.py: locales en, uz and ru, with the title and the
// model's names given per locale (ADR-0025), and five notes: "Apple" finds
// three and "Bread" one. Nothing here writes, so the tests run in parallel.
test.use({ baseURL: `http://127.0.0.1:${LOCALES_PORT}/admin/` });

test("the first visit follows the browser's language", async ({ browser }) => {
  const context = await browser.newContext({ locale: "uz-UZ" });
  const page = await context.newPage();
  const state = await watch(page);
  await page.goto(`http://127.0.0.1:${LOCALES_PORT}/admin/login`);
  await expect(page.locator("html")).toHaveAttribute("lang", "uz");
  await expect(page).toHaveTitle("Kirish · Daftar"); // <page> · <admin title> (#155)
  await expect(page.getByRole("heading", { level: 1, name: "Daftar" })).toBeVisible();
  await expect(page.getByRole("combobox")).toHaveValue("uz");
  await expect(page.getByRole("button", { name: "Kirish" })).toBeVisible();

  // Signed in, the built-in text and the host's labels are Uzbek.
  await page.getByLabel("Foydalanuvchi nomi").fill(USERNAME);
  await page.getByLabel("Parol").fill(PASSWORD);
  state.signedIn = true;
  await page.getByRole("button", { name: "Kirish" }).click();
  const nav = page.getByRole("navigation", { name: "Modellar" });
  await nav.getByRole("link", { name: "Eslatmalar" }).click();
  await expect(page.getByRole("columnheader", { name: "Matn" })).toBeVisible();
  await expect(page.getByText("5 ta yozuv")).toBeVisible();
  await expect(
    page.getByRole("checkbox", { name: "Tanlash: eslatma 1", exact: true }),
  ).toBeVisible();
  await expectClean(page, state);
  await context.close();
});

test("Russian counts take their plural forms", async ({ browser }) => {
  const context = await browser.newContext({ locale: "ru-RU" });
  const page = await context.newPage();
  const state = await watch(page);
  await page.goto(`http://127.0.0.1:${LOCALES_PORT}/admin/login`);
  await page.getByLabel("Имя пользователя").fill(USERNAME);
  await page.getByLabel("Пароль").fill(PASSWORD);
  state.signedIn = true;
  await page.getByRole("button", { name: "Войти" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Панель" })).toBeVisible();

  await page.goto(`http://127.0.0.1:${LOCALES_PORT}/admin/models/notes`);
  await expect(page.getByText("5 записей")).toBeVisible(); // many
  await page.goto(`http://127.0.0.1:${LOCALES_PORT}/admin/models/notes?q=Apple`);
  await expect(page.getByText("3 записи")).toBeVisible(); // few
  await page.goto(`http://127.0.0.1:${LOCALES_PORT}/admin/models/notes?q=Bread`);
  await expect(page.getByText("1 запись")).toBeVisible(); // one

  // An action's selection names the host's plural after a colon.
  await page.goto(`http://127.0.0.1:${LOCALES_PORT}/admin/models/notes?q=Apple`);
  await page.getByRole("checkbox", { name: "Выбрать: заметка 1", exact: true }).check();
  await page.getByRole("checkbox", { name: "Выбрать: заметка 2", exact: true }).check();
  await expect(page.getByText("Выбрано (заметки: 2)", { exact: true })).toBeVisible();
  await expectClean(page, state);
  await context.close();
});

test("the switcher changes the language, and the choice survives a reload", async ({ page }) => {
  const state = await watch(page);
  await page.goto("./");
  await signIn(page, state);
  const nav = page.getByRole("navigation", { name: "Models" });
  await expect(nav.getByRole("link", { name: "Notes" })).toBeVisible();
  await expect(page.locator("html")).toHaveAttribute("lang", "en");

  // The next /meta is asked for in Russian and answered in Russian.
  const meta = page.waitForResponse(
    (response) =>
      response.url().endsWith("/admin/api/v1/meta") &&
      response.request().headers()["accept-language"] === "ru",
  );
  await page.getByRole("banner").getByRole("combobox").selectOption("ru");
  expect((await meta).headers()["content-language"]).toBe("ru");

  await expect(page.locator("html")).toHaveAttribute("lang", "ru");
  await expect(page).toHaveTitle("Панель · Блокнот"); // the page and the admin, both in Russian
  await expect(page.getByRole("link", { name: "Заметки" }).first()).toBeVisible();

  // A list in the new language: the column label comes from the host.
  await page.getByRole("link", { name: "Заметки" }).first().click();
  await expect(page.getByRole("columnheader", { name: "Текст" })).toBeVisible();

  await page.reload();
  await expect(page.locator("html")).toHaveAttribute("lang", "ru");
  await expect(page).toHaveTitle("Заметки · Блокнот");
  await expect(page.getByRole("columnheader", { name: "Текст" })).toBeVisible();
  await expect(page.getByRole("banner").getByRole("combobox")).toHaveValue("ru");
  await expectClean(page, state);
});
