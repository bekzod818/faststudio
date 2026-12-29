import AxeBuilder from "@axe-core/playwright";
import { expect, type Locator, type Page, test } from "@playwright/test";

import { PASSWORD, USERNAME } from "./credentials";
import { LOCALES_PORT, PROTECTED_PORT, RBAC_PORT } from "./ports";
import { expectClean, toastText, watch, watchSignedIn } from "./helpers";
import { SESSION } from "./sessions";

// Accessibility checks (docs/accessibility.md): axe-core against WCAG 2.2
// A and AA in both color schemes (English, and Uzbek and Russian on the
// three-locale server), plus what axe cannot see: keyboard focus
// in dialogs and the combobox, visible focus, reflow at 320 CSS pixels, page
// titles, focus after navigation, the skip link, the disabled look of a
// select and saving an unchanged form.
const WCAG = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"];
const SCHEMES = ["light", "dark"] as const;
type Scheme = (typeof SCHEMES)[number];

async function expectAccessible(page: Page, what: string): Promise<void> {
  const { violations } = await new AxeBuilder({ page }).withTags(WCAG).analyze();
  const found = violations.map(
    (v) =>
      `${v.id}: ${v.nodes.map((n) => `${n.target.join(" ")} (${n.failureSummary ?? ""})`).join("; ")}`,
  );
  expect(found, `${what}: axe violations`).toEqual([]);
}

async function setScheme(page: Page, scheme: Scheme): Promise<void> {
  await page.emulateMedia({ colorScheme: scheme });
  await expect(page.locator("html")).toHaveClass(
    scheme === "dark" ? /\bdark\b/ : /^(?!.*\bdark\b)/,
  );
  await page.evaluate(SETTLED);
}

// Scripts run in the page (the e2e tsconfig has no DOM types).
const WITHOUT_FOCUS_INDICATOR = `(() => {
  const style = (el) => {
    const s = getComputedStyle(el);
    return [s.outlineStyle, s.outlineWidth, s.outlineColor, s.boxShadow, s.borderColor].join();
  };
  const selector = "a[href],button:not([disabled]),input:not([disabled]),select,textarea";
  return [...document.querySelectorAll(selector)]
    .filter((el) => el.getBoundingClientRect().width > 0)
    .filter((el) => {
      el.blur();
      const before = style(el);
      el.focus({ focusVisible: true });
      return style(el) === before;
    })
    .map((el) => el.tagName.toLowerCase() + " " + (el.getAttribute("aria-label") ?? el.textContent ?? "").trim());
})()`;
// Color transitions run after a scheme switch; axe must see the end state.
// Infinite animations (a loading bar's pulse) never finish: skip them.
const SETTLED = `Promise.all(
  document.getAnimations()
    .filter((a) => a.effect?.getComputedTiming().iterations !== Infinity)
    .map((a) => a.finished),
).then(() => true)`;
// The dialog, or the browser's own controls (body), may hold focus.
const FOCUS_IN_DIALOG = `(() => {
  const el = document.activeElement;
  if (el === null || el === document.body) return true;
  return document.querySelector("dialog[open]")?.contains(el) ?? false;
})()`;
const PAGE_WIDTH = "document.documentElement.scrollWidth";
const FOCUS_IN_MAIN = `document.querySelector("main")?.contains(document.activeElement) ?? false`;
// A list filter disabled in place: no page of examples/basic has a read-only
// select, and the look comes from the shared NativeSelect either way.
const DISABLED_SELECT_LOOK = `(() => {
  const select = document.querySelector("main select");
  select.disabled = true;
  const style = getComputedStyle(select);
  return { opacity: style.opacity, cursor: style.cursor };
})()`;
function escapeRegExp(text: string): string {
  return text.replace(/[.*+?^${}()|[\]\\]/gu, "\\$&");
}
/** examples/basic keeps the default `Admin(title=)`. */
const ADMIN_TITLE = "FastStudio";

/** Controls whose outline, shadow and border do not change when focused. */
async function withoutFocusIndicator(page: Page): Promise<string[]> {
  return page.evaluate<string[]>(WITHOUT_FOCUS_INDICATOR);
}

async function expectFocusReturns(page: Page, trigger: Locator): Promise<void> {
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).toBeHidden();
  await expect(trigger).toBeFocused();
}

const PAGES = [
  ["the dashboard", "./"],
  ["a list", "./models/products"],
  ["a create form", "./models/products/new"],
  ["a record with related rows and files", "./models/products/items/1"],
  ["a list of users", "./models/users"],
  ["a missing page", "./no-such-page"],
] as const;

test.describe("examples/basic", () => {
  test.use({ storageState: SESSION });

  for (const scheme of SCHEMES) {
    test(`pages pass axe in ${scheme} mode`, async ({ page }) => {
      const state = await watchSignedIn(page);
      await page.goto("./");
      await setScheme(page, scheme);
      for (const [what, url] of PAGES) {
        await page.goto(url);
        await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
        await page.waitForLoadState("networkidle");
        await expectAccessible(page, `${what} (${scheme})`);
      }
      await expectClean(page, state);
    });
  }

  test("form errors pass axe and move focus to the first invalid field", async ({ page }) => {
    const state = await watchSignedIn(page);
    await page.goto("./models/products/new");
    await page.getByRole("button", { name: "Create product" }).click();
    await expect(page.getByRole("alert")).toContainText("Please fix the highlighted fields.");
    await expect(page.getByLabel(/^Name/)).toBeFocused();
    for (const scheme of SCHEMES) {
      await setScheme(page, scheme);
      await expectAccessible(page, `form errors (${scheme})`);
    }
    await expectClean(page, state);
  });

  test("list filters pass axe with the picker open and a range error shown", async ({ page }) => {
    const state = await watchSignedIn(page);
    // Applied filters show their clear buttons (ADR-0032).
    await page.goto(
      "./models/products?filter[category_id]=1&filter[created_at][gte]=2026-01-06T05:00%2B05:00",
    );
    await expect(page.getByRole("combobox", { name: "Category" })).toHaveValue("Hardware");
    const price = page.getByRole("group", { name: "Price" });
    await price.getByLabel("From").fill("60");
    await price.getByLabel("To").fill("20");
    await price.getByLabel("To").press("Enter");
    await expect(price.getByRole("alert")).toBeVisible();
    for (const scheme of SCHEMES) {
      await setScheme(page, scheme);
      // Opened from the keyboard: the listbox and its options are in the tree.
      await page.getByRole("combobox", { name: "Category" }).focus();
      await page.keyboard.press("ArrowDown");
      await expect(page.getByRole("option", { name: "Books" })).toBeVisible();
      await expectAccessible(page, `list filters (${scheme})`);
      await page.keyboard.press("Escape");
    }
    await expectClean(page, state);
  });

  test("the confirm dialog starts on Cancel, keeps Tab inside and gives focus back", async ({
    page,
  }) => {
    const state = await watchSignedIn(page);
    await page.goto("./models/products/items/1");
    const trigger = page.getByRole("button", { name: "Delete" });
    await trigger.focus();
    await page.keyboard.press("Enter");
    const dialog = page.getByRole("dialog");
    await expect(dialog.getByRole("button", { name: "Cancel" })).toBeFocused();
    await page.keyboard.press("Tab");
    await expect(dialog.getByRole("button", { name: "Delete" })).toBeFocused();
    // A native modal dialog: past its last control, focus goes to the
    // browser's own controls, never to the page behind it.
    for (let i = 0; i < 3; i++) {
      await page.keyboard.press("Tab");
      expect(await page.evaluate<boolean>(FOCUS_IN_DIALOG)).toBe(true);
    }
    for (const scheme of SCHEMES) {
      await setScheme(page, scheme);
      await expectAccessible(page, `confirm dialog (${scheme})`);
    }
    await expectFocusReturns(page, trigger);
    await expectClean(page, state);
  });

  test("every control shows a focus indicator", async ({ page }) => {
    const state = await watchSignedIn(page);
    for (const url of [
      "./",
      "./models/products",
      "./models/products/new",
      "./models/products/items/1",
    ]) {
      await page.goto(url);
      await page.waitForLoadState("networkidle");
      await page.keyboard.press("Tab"); // keyboard modality, so :focus-visible applies
      expect(await withoutFocusIndicator(page), url).toEqual([]);
    }
    await expectClean(page, state);
  });

  test("pages reflow at 320 CSS pixels: only tables scroll sideways", async ({ page }) => {
    const state = await watchSignedIn(page);
    await page.setViewportSize({ width: 320, height: 640 });
    for (const url of ["./", "./models/products", "./models/users", "./models/products/items/1"]) {
      await page.goto(url);
      await page.waitForLoadState("networkidle");
      const width = await page.evaluate<number>(PAGE_WIDTH);
      expect(width, url).toBeLessThanOrEqual(320);
    }
    await expectClean(page, state);
  });
});

test.describe("examples/basic: keyboard and screen reader aids", () => {
  test.use({ storageState: SESSION });

  test("every page has its own title, led by its heading (#155)", async ({ page }) => {
    const state = await watchSignedIn(page);
    const titles: string[] = [];
    for (const [what, url] of PAGES) {
      await page.goto(url);
      const heading = page.getByRole("heading", { level: 1 });
      await expect(heading).toBeVisible();
      const name = ((await heading.textContent()) ?? "").trim();
      await expect(page, what).toHaveTitle(`${name} · ${ADMIN_TITLE}`);
      titles.push(await page.title());
    }
    expect(new Set(titles).size, titles.join(" | ")).toBe(PAGES.length);
    await expectClean(page, state);
  });

  test("in-app navigation moves focus to the new page's heading (#156)", async ({ page }) => {
    const state = await watchSignedIn(page);
    await page.goto("./");
    const dashboard = page.getByRole("heading", { level: 1, name: "Dashboard" });
    await expect(dashboard).toBeVisible();
    await expect(dashboard).not.toBeFocused(); // not on the first load
    await page
      .getByRole("navigation", { name: "Models" })
      .getByRole("link", { name: "Products" })
      .click();
    await expect(page.getByRole("heading", { level: 1, name: "Products" })).toBeFocused();
    // A search changes only the query string: focus stays where the admin is typing.
    const search = page.getByRole("searchbox", { name: "Search products" });
    await search.fill("a");
    await expect(page).toHaveURL(/[?&]q=a/);
    await page.waitForLoadState("networkidle");
    await expect(search).toBeFocused();
    // Into a form: its heading, announced as the new page.
    await page.getByRole("link", { name: "Add product" }).click();
    await expect(page.getByRole("heading", { level: 1, name: "Add product" })).toBeFocused();
    await expectClean(page, state);
  });

  test("the skip link is the first stop and moves focus to main (#157)", async ({ page }) => {
    const state = await watchSignedIn(page);
    await page.goto("./models/products");
    await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
    const skip = page.getByRole("link", { name: "Skip to main content" });
    expect((await skip.boundingBox())?.width ?? 0).toBeLessThanOrEqual(1); // hidden until focused
    await page.keyboard.press("Tab");
    await expect(skip).toBeFocused();
    expect((await skip.boundingBox())?.width ?? 0).toBeGreaterThan(20); // shown while focused
    await page.keyboard.press("Enter");
    await expect(page.getByRole("main")).toBeFocused();
    await expect(page).toHaveURL(/\/models\/products$/); // no hash, no new history entry
    await page.keyboard.press("Tab");
    expect(await page.evaluate<boolean>(FOCUS_IN_MAIN)).toBe(true);
    await expectClean(page, state);
  });

  test("a disabled select looks disabled, like the other fields (#134)", async ({ page }) => {
    const state = await watchSignedIn(page);
    await page.goto("./models/products");
    await expect(page.locator("main select").first()).toBeVisible();
    expect(await page.evaluate(DISABLED_SELECT_LOOK)).toEqual({
      opacity: "0.5",
      cursor: "not-allowed",
    });
    await expectClean(page, state);
  });

  test("saving an unchanged form says so and sends nothing (#158)", async ({ page }) => {
    const state = await watchSignedIn(page);
    const writes: string[] = [];
    page.on("request", (request) => {
      if (request.method() !== "GET") writes.push(`${request.method()} ${request.url()}`);
    });
    await page.goto("./models/products/items/1");
    const save = page.getByRole("button", { name: "Save changes" });
    await expect(save).toBeEnabled();
    await save.focus();
    await page.keyboard.press("Enter");
    await expect(toastText(page, "No changes to save.")).toBeVisible();
    await page.waitForLoadState("networkidle");
    expect(writes).toEqual([]);
    await expectClean(page, state);
  });
});

test("a sign-in error is readable in both modes", async ({ page }) => {
  // One failed attempt, as a fresh username: it counts against the server's
  // per-client login budget, never against the shared test admin's.
  const state = await watch(page, { allowLogin401: true });
  await page.goto("./login");
  await page.getByLabel("Username").fill(`a11y-nobody-${String(Date.now())}`);
  await page.getByLabel("Password").fill("not the password 4182");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("alert")).toHaveText("Invalid username or password.");
  for (const scheme of SCHEMES) {
    await setScheme(page, scheme);
    await expectAccessible(page, `sign-in error (${scheme})`);
  }
  await expectClean(page, state);
});

// tests/e2e/locales_server.py (en, uz, ru; the host's labels per locale):
// the same axe checks on the built-in Uzbek and Russian text. It has no
// password endpoints, so the password page is checked in English only
// (examples/rbac, below). One sign-in for the whole test (login budget); the
// locale is switched through the stored choice (faststudio:locale), as the
// language switcher keeps it.
test.describe("tests/e2e/locales_server.py", () => {
  test.use({ baseURL: `http://127.0.0.1:${LOCALES_PORT}/admin/` });

  const LOCALES = ["uz", "ru"] as const;
  const ROUTES = [
    ["the dashboard", "./"],
    ["a list", "./models/notes"],
    ["a record", "./models/notes/items/1"],
  ] as const;

  async function storeLocale(page: Page, locale: string): Promise<void> {
    await page.evaluate(`localStorage.setItem("faststudio:locale", "${locale}")`);
  }

  test("Uzbek and Russian pages pass axe in both modes", async ({ page }) => {
    const state = await watch(page);
    await page.goto("./login");
    for (const locale of LOCALES) {
      await storeLocale(page, locale);
      await page.reload();
      await expect(page.locator("html")).toHaveAttribute("lang", locale);
      await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
      for (const scheme of SCHEMES) {
        await setScheme(page, scheme);
        await expectAccessible(page, `sign-in page (${locale}, ${scheme})`);
      }
    }
    await page.locator("#username").fill(USERNAME);
    await page.locator("#password").fill(PASSWORD);
    state.signedIn = true;
    await page.locator("button[type=submit]").click();
    await expect(page).not.toHaveURL(/\/login/u);
    for (const locale of LOCALES) {
      await storeLocale(page, locale);
      for (const [what, url] of ROUTES) {
        await page.goto(url);
        await expect(page.locator("html")).toHaveAttribute("lang", locale);
        await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
        await page.waitForLoadState("networkidle");
        for (const scheme of SCHEMES) {
          await setScheme(page, scheme);
          await expectAccessible(page, `${what} (${locale}, ${scheme})`);
        }
      }
    }
    // The record checked is its edit form (Russian, the last locale), not a missing page.
    await page.goto("./models/notes/items/1");
    await expect(page.getByRole("button", { name: "Сохранить изменения" })).toBeVisible();
    await expectClean(page, state);
  });
});

// tests/e2e/protected_server.py (ADR-0031 §1-2): the sign-in notice, and a
// protected account's badge in the list and on its read-only record. One
// sign-in for the whole test (login budget).
test.describe("tests/e2e/protected_server.py", () => {
  test.use({ baseURL: `http://127.0.0.1:${PROTECTED_PORT}/admin/` });

  test("the sign-in notice and protected accounts pass axe in both modes", async ({ page }) => {
    const state = await watch(page);
    await page.goto("./login");
    await expect(page.getByRole("region", { name: "Notice" })).toBeVisible();
    for (const scheme of SCHEMES) {
      await setScheme(page, scheme);
      await expectAccessible(page, `sign-in page with a notice (${scheme})`);
    }
    await page.getByLabel("Username").fill(USERNAME);
    await page.getByLabel("Password").fill(PASSWORD);
    state.signedIn = true;
    await page.getByRole("button", { name: "Sign in" }).click();
    await expect(page.getByRole("heading", { level: 1, name: "Dashboard" })).toBeVisible();
    for (const [what, url] of [
      ["a list with a protected account", "./models/staff"],
      ["a protected account's record", "./models/staff/items/1"],
    ] as const) {
      await page.goto(url);
      await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
      await expect(page.getByText("Protected account").first()).toBeVisible();
      await page.waitForLoadState("networkidle");
      for (const scheme of SCHEMES) {
        await setScheme(page, scheme);
        await expectAccessible(page, `${what} (${scheme})`);
      }
    }
    await expectClean(page, state);
  });
});

test.describe("examples/rbac", () => {
  test.use({ baseURL: `http://127.0.0.1:${RBAC_PORT}/admin/` });

  test("contrib.auth pages, the combobox and dialogs", async ({ page }) => {
    const state = await watch(page);
    await page.goto("./login");
    await expect(page).toHaveTitle(/^Sign in · ./u);
    for (const scheme of SCHEMES) {
      await setScheme(page, scheme);
      await expectAccessible(page, `sign-in page (${scheme})`);
    }
    // One sign-in for the whole test (login budget).
    await page.getByLabel("Username").fill(USERNAME);
    await page.getByLabel("Password").fill(PASSWORD);
    state.signedIn = true;
    await page.getByRole("button", { name: "Sign in" }).click();
    await expect(page.getByRole("heading", { level: 1, name: "Dashboard" })).toBeVisible();

    for (const scheme of SCHEMES) {
      await setScheme(page, scheme);
      for (const url of [
        "./models/articles",
        "./models/faststudio_audit_event",
        "./models/faststudio_user",
        "./models/faststudio_group/new",
        "./account/password",
      ]) {
        await page.goto(url);
        const heading = page.getByRole("heading", { level: 1 });
        await expect(heading).toBeVisible();
        const name = ((await heading.textContent()) ?? "").trim();
        await expect(page, url).toHaveTitle(new RegExp(`^${escapeRegExp(name)} · .`, "u"));
        await page.waitForLoadState("networkidle");
        await expectAccessible(page, `${url} (${scheme})`);
      }
    }

    // The permissions combobox: the ARIA combobox pattern, keyboard only.
    await page.goto("./models/faststudio_group/new");
    const box = page.getByRole("combobox", { name: "Permissions" });
    await box.fill("articles.");
    await expect(box).toHaveAttribute("aria-expanded", "true");
    // The search runs after typing stops, and starting it resets the
    // highlighted option; the old list stays until its results arrive. Once
    // only matching options are listed, the highlight is stable.
    const listbox = page.getByRole("listbox");
    await expect(listbox.getByRole("option", { name: /^articles\./ }).first()).toBeVisible();
    await expect(listbox.getByRole("option", { name: /^(?!articles\.)/ })).toHaveCount(0);
    await page.keyboard.press("ArrowDown");
    await expect(box).toHaveAttribute("aria-activedescendant", /.+/);
    const active = await box.getAttribute("aria-activedescendant");
    // It names an option of the open listbox.
    await expect(listbox.locator(`[id="${String(active)}"]`)).toHaveRole("option");
    await expect(box).toBeFocused();
    await expectAccessible(page, "open combobox");
    await page.keyboard.press("Enter");
    await expect(page.getByRole("list", { name: "Selected Permissions" })).toContainText(
      "articles.",
    );

    // Set password: a dialog with a form; Escape gives focus back.
    await page.goto("./models/faststudio_user/new");
    await page.getByLabel(/Username/).fill(`a11y-${String(Date.now())}`);
    await page.getByRole("button", { name: "Create user" }).click();
    const setPassword = page.getByRole("button", { name: "Set password" });
    await setPassword.focus();
    await page.keyboard.press("Enter");
    await expect(page.getByRole("dialog")).toBeVisible();
    // A dialog that holds a form starts on its first field (#161).
    await expect(
      page.getByRole("dialog").getByLabel("New password", { exact: true }),
    ).toBeFocused();
    await expectAccessible(page, "set-password dialog");
    await expectFocusReturns(page, setPassword);

    // An action's confirmation.
    await page.goto("./models/articles");
    await page
      .getByRole("checkbox", { name: /^Select article / })
      .first()
      .check();
    await page.getByRole("combobox", { name: "Action" }).selectOption("Publish");
    const run = page.getByRole("button", { name: "Run" });
    await run.focus();
    await page.keyboard.press("Enter");
    await expect(page.getByRole("dialog")).toContainText("Publish now?");
    await expectAccessible(page, "action dialog");
    await expectFocusReturns(page, run);
    await expectClean(page, state);
  });
});
