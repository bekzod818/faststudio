import { expect, test, type Locator, type Page } from "@playwright/test";

import { THEME_PORT } from "./ports";

import { expectClean, signIn, watch } from "./helpers";

// tests/e2e/theme_server.py (ADR-0026): primary #7c3aed (light) and #c4b5fd
// (dark), a font family, a PNG favicon, and SVG logos. The light logo
// (120x40) styles itself with a `style=` attribute and a `<style>` element;
// the dark logo (96x32) uses presentation attributes. A logo with a natural
// size rendered: the sandbox CSP on /branding did not block the SVG.
test.use({ baseURL: `http://127.0.0.1:${THEME_PORT}/admin/` });

const TITLE = "Violet Desk";
const LIGHT = { primary: "#7c3aed", button: "rgb(124, 58, 237)", logo: /\/branding\/logo\./u };
const DARK = { primary: "#c4b5fd", button: "rgb(196, 181, 253)", logo: /\/branding\/logo-dark\./u };

function naturalWidth(image: Locator): Promise<number> {
  return image.evaluate((img) => (img as unknown as { naturalWidth: number }).naturalWidth);
}

async function primary(page: Page): Promise<string> {
  const value: unknown = await page.evaluate(
    "getComputedStyle(document.documentElement).getPropertyValue('--fs-primary').trim()",
  );
  return String(value);
}

async function expectLogo(image: Locator, src: RegExp, width: number): Promise<void> {
  await expect(image).toBeVisible();
  await expect(image).toHaveAttribute("src", src);
  await expect(image).toHaveAttribute("alt", TITLE);
  await expect.poll(() => naturalWidth(image)).toBe(width);
}

async function expectFavicon(page: Page): Promise<void> {
  const icon = page.locator('link[rel="icon"]');
  await expect(icon).toHaveCount(1);
  const href = await icon.getAttribute("href");
  expect(href).toMatch(/^\.\/branding\/favicon\.[0-9a-f]+\.png$/u);
  const response = await page.request.get(href ?? "");
  expect(response.status()).toBe(200);
  expect(response.headers()["content-type"]).toBe("image/png");
}

test.describe("light mode", () => {
  test.use({ colorScheme: "light" });

  test("brands the login page and the layout", async ({ page }) => {
    const state = await watch(page);
    await page.goto("./login");
    const heading = page.getByRole("heading", { level: 1, name: TITLE });
    await expectLogo(heading.getByRole("img", { name: TITLE }), LIGHT.logo, 120);
    await expectFavicon(page);
    expect(await primary(page)).toBe(LIGHT.primary);
    await expect(page.getByRole("button", { name: "Sign in" })).toHaveCSS(
      "background-color",
      LIGHT.button,
    );
    await expect(page.locator("body")).toHaveCSS("font-family", /^"Fs Theme Test", /u);

    await signIn(page, state);
    const home = page.getByRole("link", { name: TITLE, exact: true });
    await expectLogo(home.getByRole("img", { name: TITLE }), LIGHT.logo, 120);
    await expect(home.getByText(TITLE)).toBeVisible();
    await expectClean(page, state);
  });
});

test.describe("dark mode", () => {
  test.use({ colorScheme: "dark" });

  test("shows the dark logo and color, and follows a switch to light", async ({ page }) => {
    const state = await watch(page);
    await page.goto("./login");
    await expect(page.locator("html")).toHaveClass(/\bdark\b/u);
    const heading = page.getByRole("heading", { level: 1, name: TITLE });
    await expectLogo(heading.getByRole("img", { name: TITLE }), DARK.logo, 96);
    await expectFavicon(page);
    expect(await primary(page)).toBe(DARK.primary);
    await expect(page.getByRole("button", { name: "Sign in" })).toHaveCSS(
      "background-color",
      DARK.button,
    );

    await signIn(page, state);
    const home = page.getByRole("link", { name: TITLE, exact: true });
    await expectLogo(home.getByRole("img", { name: TITLE }), DARK.logo, 96);

    // System (dark) -> light: the logo and the primary follow at once.
    await page.getByRole("button", { name: /theme/iu }).click();
    await expect(page.locator("html")).not.toHaveClass(/\bdark\b/u);
    await expectLogo(home.getByRole("img", { name: TITLE }), LIGHT.logo, 120);
    expect(await primary(page)).toBe(LIGHT.primary);
    await expectClean(page, state);
  });
});
