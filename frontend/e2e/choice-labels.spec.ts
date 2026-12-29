import { expect, test } from "@playwright/test";

import { expectClean, watchSignedIn } from "./helpers";
import { DASHBOARD_PORT } from "./ports";
import { DASHBOARD_SESSION } from "./sessions";

// Enum choice labels per locale (ModelAdmin.choice_labels, ADR-0033, #143).
// examples/basic labels its Status choices in English, Uzbek and Russian;
// the demo products (db.py) are 7 drafts, 8 published, 8 archived and 7
// without a status, and product 1 is published. The browser's language picks
// the locale (nothing is stored before a switch). Nothing here writes, so it
// runs on the dashboard's examples/basic (DASHBOARD_PORT) with its session.

const LOCALES = {
  uz: {
    browser: "uz-UZ",
    products: "Mahsulotlar",
    status: "Holati",
    draft: "Qoralama",
    published: "Nashr qilingan",
    archived: "Arxivlangan",
    chart: "Holat boʻyicha mahsulotlar",
    showTable: "Jadval koʻrinishida",
  },
  ru: {
    browser: "ru-RU",
    products: "Товары",
    status: "Статус",
    draft: "Черновик",
    published: "Опубликован",
    archived: "В архиве",
    chart: "Товары по статусам",
    showTable: "Показать таблицей",
  },
} as const;

for (const [locale, text] of Object.entries(LOCALES)) {
  test.describe(`enum choices in ${locale}`, () => {
    test.use({
      baseURL: `http://127.0.0.1:${DASHBOARD_PORT}/admin/`,
      storageState: DASHBOARD_SESSION,
      locale: text.browser,
    });

    test("the list, its filter and the form show the localized label", async ({ page }) => {
      const state = await watchSignedIn(page);
      await page.goto("./models/products");
      await expect(page.locator("html")).toHaveAttribute("lang", locale);
      const rows = page.getByRole("table", { name: text.products }).locator("tbody tr");
      await expect(rows.first()).toContainText(text.published);

      // The filter's options are labelled; the URL keeps the member name.
      const filter = page.getByRole("combobox", { name: text.status });
      await expect(filter.locator("option", { hasText: text.draft })).toHaveCount(1);
      await filter.selectOption({ label: text.published });
      await expect(page).toHaveURL(/filter%5Bstatus%5D=PUBLISHED(&|$)/);
      await expect(filter).toHaveValue("PUBLISHED");
      await expect(rows).toHaveCount(8);
      await expect(rows.filter({ hasText: text.published })).toHaveCount(8);

      // The form select: the value is the member name, the option text the label.
      await page.goto("./models/products/items/1");
      const select = page.getByRole("combobox", { name: text.status });
      await expect(select).toHaveValue("PUBLISHED");
      await expect(select.locator("option:checked")).toHaveText(text.published);
      await expect(select.locator("option", { hasText: text.archived })).toHaveCount(1);
      await expectClean(page, state);
    });

    test("the dashboard chart and its table show the localized label", async ({ page }) => {
      const state = await watchSignedIn(page);
      await page.goto("./");
      const byStatus = page.getByRole("region", { name: text.chart });
      await expect(byStatus.getByRole("img")).toBeVisible();
      await byStatus.getByRole("button", { name: text.showTable }).click();
      const table = byStatus.getByRole("table", { name: text.chart });
      await expect(table.getByRole("row", { name: `${text.published} 8` })).toBeVisible();
      await expect(table.getByRole("row", { name: `${text.archived} 8` })).toBeVisible();
      await expect(table.getByRole("row", { name: `${text.draft} 7` })).toBeVisible();
      await expectClean(page, state);
    });
  });
}
