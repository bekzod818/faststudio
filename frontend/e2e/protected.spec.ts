import { expect, type APIResponse, type Page, test } from "@playwright/test";

import { PASSWORD, USERNAME } from "./credentials";
import { expectClean, watch, type Watch } from "./helpers";
import { PROTECTED_PORT } from "./ports";

// tests/e2e/protected_server.py (ADR-0031 §1-2): a sign-in notice, and the
// protected account "demo" (id 1) next to an ordinary one, "clerk" (id 2).
// Each test signs in once (login budget); tests that sign in as "demo" never
// end its sessions, which the server refuses anyway.
test.use({ baseURL: `http://127.0.0.1:${PROTECTED_PORT}/admin/` });

const DEMO = "demo";
const DEMO_PASSWORD = "e2e-demo-only-password"; // test-only, as in protected_server.py
const NOTICE = `Demo: sign in as ${DEMO} / ${DEMO_PASSWORD}\nData resets every 30 minutes. <b>Not bold</b>`;

async function signInAs(page: Page, state: Watch, username: string, password: string) {
  await page.goto("./login");
  await page.getByLabel("Username").fill(username);
  await page.getByLabel("Password").fill(password);
  state.signedIn = true;
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Dashboard" })).toBeVisible();
}

async function csrf(page: Page): Promise<Record<string, string>> {
  const cookie = (await page.context().cookies()).find((c) => c.name === "faststudio_csrftoken");
  return { "x-faststudio-csrf": cookie?.value ?? "" };
}

async function expectProtectedRefusal(response: APIResponse): Promise<void> {
  expect(response.status()).toBe(409);
  const body = (await response.json()) as { error: { code: string; message: string } };
  expect(body.error.code).toBe("protected_account");
  expect(body.error.message).toBe("This account is protected and cannot be changed here.");
}

test("the sign-in notice is plain text above the form, line breaks kept", async ({ page }) => {
  const state = await watch(page);
  await page.goto("./login");
  const region = page.getByRole("region", { name: "Notice" });
  await expect(region).toBeVisible();
  const text = region.locator("p");
  // The exact text, markup included: never parsed as HTML.
  expect(await text.textContent()).toBe(NOTICE);
  await expect(region.locator("b, a, img")).toHaveCount(0);
  await expect(text).toHaveCSS("white-space", "pre-line");
  // pre-line keeps the line break: two lines on screen.
  await expect(text).toHaveJSProperty("innerText", NOTICE);
  // Above the form, so it is read first.
  const notice = await region.boundingBox();
  const username = await page.getByLabel("Username").boundingBox();
  expect(notice !== null && username !== null && notice.y < username.y).toBe(true);
  await expectClean(page, state);
});

test("an admin sees protected accounts marked, without the controls the server refuses", async ({
  page,
}) => {
  const state = await watch(page);
  await signInAs(page, state, USERNAME, PASSWORD);

  // The list: a badge on "demo", and no selection for it.
  await page.goto("./models/staff");
  const demoRow = page.getByRole("row").filter({ hasText: DEMO });
  const clerkRow = page.getByRole("row").filter({ hasText: "clerk" });
  await expect(demoRow.getByText("Protected account")).toBeVisible();
  await expect(demoRow.getByRole("checkbox")).toHaveCount(0);
  await expect(clerkRow.getByText("Protected account")).toHaveCount(0);
  await expect(clerkRow.getByRole("checkbox")).toBeEnabled();

  // The record: read-only, with no delete or set-password.
  await page.goto("./models/staff/items/1");
  await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
  await expect(page.getByText("Protected account")).toBeVisible();
  await expect(page.getByLabel(/Username/)).toBeDisabled();
  await expect(page.getByRole("button", { name: "Save changes" })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Delete" })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Set password" })).toHaveCount(0);

  // An ordinary account keeps them.
  await page.goto("./models/staff/items/2");
  await expect(page.getByRole("button", { name: "Set password" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Delete" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Save changes" })).toBeVisible();

  // The server is the boundary: crafted requests are refused.
  const headers = await csrf(page);
  await expectProtectedRefusal(
    await page.request.patch("./api/v1/models/staff/items/1", {
      data: { username: "renamed" },
      headers,
    }),
  );
  await expectProtectedRefusal(
    await page.request.post("./api/v1/models/staff/items/1/password", {
      data: { new_password: "another long passphrase" },
      headers,
    }),
  );
  await expectProtectedRefusal(
    await page.request.delete("./api/v1/models/staff/items/1", { headers }),
  );
  // delete_selected is refused as a whole: the ordinary account stays too.
  await expectProtectedRefusal(
    await page.request.post("./api/v1/models/staff/actions/delete_selected", {
      data: { pks: ["2", "1"] },
      headers,
    }),
  );
  expect((await page.request.get("./api/v1/models/staff/items/2")).status()).toBe(200);
  const demo = (await (await page.request.get("./api/v1/models/staff/items/1")).json()) as {
    data: { username: string };
    account_protected: boolean;
  };
  expect(demo.data.username).toBe(DEMO);
  expect(demo.account_protected).toBe(true);
  await expectClean(page, state);
});

test("signed in as a protected account: no password change or sign-out everywhere", async ({
  page,
}) => {
  const state = await watch(page);
  await signInAs(page, state, DEMO, DEMO_PASSWORD);
  await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();
  await expect(page.getByRole("link", { name: "Change password" })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Sign out everywhere" })).toHaveCount(0);
  await page.goto("./account/password");
  await expect(page.getByRole("heading", { level: 1, name: "Page not found" })).toBeVisible();

  // The server refuses both all the same, and the session stays.
  const headers = await csrf(page);
  await expectProtectedRefusal(
    await page.request.post("./api/v1/auth/password", {
      data: { current_password: DEMO_PASSWORD, new_password: "another long passphrase" },
      headers,
    }),
  );
  await expectProtectedRefusal(
    await page.request.post("./api/v1/auth/sign-out-everywhere", { headers }),
  );
  expect((await page.request.get("./api/v1/auth/me")).status()).toBe(200);
  await expectClean(page, state);
});
