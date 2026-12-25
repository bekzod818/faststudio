import { expect, test, type Page } from "@playwright/test";

import { expectClean, toastText, watchSignedIn } from "./helpers";
import { SESSION } from "./sessions";

// Signed in with the saved session (sessions.ts).
test.use({ storageState: SESSION });
// One upload per admin account at a time (api/uploads.py, 429 otherwise):
// these tests share one account, so they run one after another in one
// worker ("default": in order, and a failure does not skip the rest).
test.describe.configure({ mode: "default" });

// examples/basic: products have `photo` (image, 2 MB) and `manual` (PDF, 5 MB).

/** A valid 1x1 PNG, so the inline preview really decodes. */
const PNG = Buffer.from(
  "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==",
  "base64",
);
const PDF = Buffer.from("%PDF-1.7\n1 0 obj << >> endobj\ntrailer << >>\n%%EOF\n");

async function choose(page: Page, label: string, name: string, mimeType: string, buffer: Buffer) {
  await page.getByLabel(label, { exact: true }).setInputFiles({ name, mimeType, buffer });
}

test("uploads, previews, downloads, replaces and removes files", async ({ page }) => {
  const state = await watchSignedIn(page);
  await page.goto("./models/products/items/3");
  await expect(page.getByText("No file").first()).toBeVisible();

  // Two fields chosen right after each other upload one after the other.
  await choose(page, "Photo", "Red Chair.png", "image/png", PNG);
  await choose(page, "Manual", "guide.pdf", "application/pdf", PDF);
  await expect(page.getByText("New file, saved with the form.")).toHaveCount(2);
  await page.getByRole("button", { name: "Save changes" }).click();
  await expect(toastText(page, "Changes saved.")).toBeVisible();

  // Stored: names link their downloads; the image previews inline.
  const preview = page.getByRole("img", { name: "Photo: Red_Chair.png" });
  await expect(preview).toBeVisible();
  await expect
    .poll(() =>
      preview.evaluate((img) => (img as unknown as { naturalWidth: number }).naturalWidth),
    )
    .toBe(1);
  const manual = page.getByRole("link", { name: "guide.pdf" });
  const [download] = await Promise.all([page.waitForEvent("download"), manual.click()]);
  expect(download.suggestedFilename()).toBe("guide.pdf");

  // The download answers with its own sandboxing policy.
  const href = await manual.getAttribute("href");
  const response = await page.request.get(href ?? "");
  expect(response.status()).toBe(200);
  expect(response.headers()["content-security-policy"]).toMatch(/^sandbox; default-src 'none'/);
  expect(response.headers()["content-disposition"]).toBe("attachment; filename*=UTF-8''guide.pdf");
  expect(await response.body()).toEqual(PDF);

  // The list links the file too.
  await page.goto("./models/products?ordering=id");
  await expect(page.getByRole("link", { name: "Red_Chair.png" })).toBeVisible();

  // Replace, then remove.
  await page.goto("./models/products/items/3");
  await choose(page, "Photo", "blue.png", "image/png", PNG);
  await page.getByRole("button", { name: "Save changes" }).click();
  await expect(toastText(page, "Changes saved.")).toBeVisible();
  await expect(page.getByRole("img", { name: "Photo: blue.png" })).toBeVisible();
  const replaced = await page.request.get(href?.replace("/manual", "/photo") ?? "");
  expect(replaced.headers()["content-disposition"]).toBe("attachment; filename*=UTF-8''blue.png");
  expect(await replaced.body()).toEqual(PNG);

  await page.getByRole("button", { name: "Remove" }).first().click();
  await page.getByRole("button", { name: "Save changes" }).click();
  await expect(toastText(page, "Changes saved.")).toBeVisible();
  // No upload preview is left (the header keeps the example's logo).
  await expect(page.getByRole("main").getByRole("img")).toHaveCount(0);
  const gone = await page.request.get(href?.replace("/manual", "/photo") ?? "");
  expect(gone.status()).toBe(404);
  await expectClean(page, state);
});

test("refuses a file of the wrong type, next to its field", async ({ page }) => {
  const state = await watchSignedIn(page);
  await page.goto("./models/products/items/4");
  await choose(page, "Manual", "notes.pdf", "application/pdf", Buffer.from("not a pdf"));
  await expect(page.getByRole("alert")).toBeVisible();
  await expect(page.getByText("New file, saved with the form.")).toHaveCount(0);
  // The refusal itself is the expected 422.
  state.problems = state.problems.filter((problem) => !/status of 422/.test(problem));
  await expectClean(page, state);
});
