import { expect, test as setup } from "@playwright/test";

import { PASSWORD, USERNAME } from "./credentials";
import { DASHBOARD_PORT, PORT } from "./ports";
import { DASHBOARD_SESSION, SESSION } from "./sessions";

// One real sign-in per server; the specs listed in sessions.ts reuse it.
for (const [port, file] of [
  [PORT, SESSION],
  [DASHBOARD_PORT, DASHBOARD_SESSION],
] as const) {
  setup(`sign in on ${port}`, async ({ page }) => {
    await page.goto(`http://127.0.0.1:${port}/admin/login`);
    await page.getByLabel("Username").fill(USERNAME);
    await page.getByLabel("Password").fill(PASSWORD);
    await page.getByRole("button", { name: "Sign in" }).click();
    await expect(page.getByRole("heading", { level: 1, name: "Dashboard" })).toBeVisible();
    await page.context().storageState({ path: file });
  });
}
