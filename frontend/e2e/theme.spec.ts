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

// This config has no DOM types: the page side is typed structurally.
interface PageImage {
  naturalWidth: number;
  naturalHeight: number;
}
interface PageCanvas {
  width: number;
  height: number;
  getContext(kind: "2d"): {
    drawImage(image: PageImage, x: number, y: number): void;
    getImageData(x: number, y: number, w: number, h: number): { data: ArrayLike<number> };
  } | null;
}

/** The RGB of one pixel of the loaded image, drawn at its natural size. */
function pixel(image: Locator, x: number, y: number): Promise<string> {
  return image.evaluate(
    (element, [px, py]) => {
      const img = element as unknown as PageImage;
      const page = globalThis as unknown as {
        document: { createElement(tag: "canvas"): PageCanvas };
      };
      const canvas = page.document.createElement("canvas");
      canvas.width = img.naturalWidth;
      canvas.height = img.naturalHeight;
      const context = canvas.getContext("2d");
      if (context === null) return "no 2d context";
      context.drawImage(img, 0, 0);
      const { data } = context.getImageData(px, py, 1, 1);
      return `rgb(${String(data[0])}, ${String(data[1])}, ${String(data[2])})`;
    },
    [x, y] as const,
  );
}

/**
 * The logo is shown, decoded at its natural size, and painted with its own
 * styles: each `[x, y, rgb]` is one pixel the SVG colors (in the light logo,
 * through a `<style>` element and a `style=` attribute, which a CSP applied
 * to the image would drop, leaving them black).
 */
async function expectLogo(
  image: Locator,
  src: RegExp,
  width: number,
  pixels: readonly (readonly [number, number, string])[],
): Promise<void> {
  await expect(image).toBeVisible();
  await expect(image).toHaveAttribute("src", src);
  await expect(image).toHaveAttribute("alt", TITLE);
  await expect.poll(() => naturalWidth(image)).toBe(width);
  for (const [x, y, rgb] of pixels) {
    expect(await pixel(image, x, y)).toBe(rgb);
  }
}

/** `<style>` paints the square, `style=` the circle (tests/e2e/theme_server.py). */
const LIGHT_PIXELS = [
  [20, 20, "rgb(124, 58, 237)"],
  [80, 20, "rgb(91, 33, 182)"],
] as const;
/** Presentation attributes only. */
const DARK_PIXELS = [
  [16, 16, "rgb(196, 181, 253)"],
  [64, 16, "rgb(237, 233, 254)"],
] as const;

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
    await expectLogo(heading.getByRole("img", { name: TITLE }), LIGHT.logo, 120, LIGHT_PIXELS);
    await expectFavicon(page);
    expect(await primary(page)).toBe(LIGHT.primary);
    await expect(page.getByRole("button", { name: "Sign in" })).toHaveCSS(
      "background-color",
      LIGHT.button,
    );
    await expect(page.locator("body")).toHaveCSS("font-family", /^"Fs Theme Test", /u);

    await signIn(page, state);
    const home = page.getByRole("link", { name: TITLE, exact: true });
    await expectLogo(home.getByRole("img", { name: TITLE }), LIGHT.logo, 120, LIGHT_PIXELS);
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
    await expectLogo(heading.getByRole("img", { name: TITLE }), DARK.logo, 96, DARK_PIXELS);
    await expectFavicon(page);
    expect(await primary(page)).toBe(DARK.primary);
    await expect(page.getByRole("button", { name: "Sign in" })).toHaveCSS(
      "background-color",
      DARK.button,
    );

    await signIn(page, state);
    const home = page.getByRole("link", { name: TITLE, exact: true });
    await expectLogo(home.getByRole("img", { name: TITLE }), DARK.logo, 96, DARK_PIXELS);

    // System (dark) -> light: the logo and the primary follow at once.
    await page.getByRole("button", { name: /theme/iu }).click();
    await expect(page.locator("html")).not.toHaveClass(/\bdark\b/u);
    await expectLogo(home.getByRole("img", { name: TITLE }), LIGHT.logo, 120, LIGHT_PIXELS);
    expect(await primary(page)).toBe(LIGHT.primary);
    await expectClean(page, state);
  });
});
