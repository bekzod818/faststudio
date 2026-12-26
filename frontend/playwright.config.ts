import { randomBytes } from "node:crypto";

import { defineConfig, devices } from "@playwright/test";

import { PASSWORD, USERNAME } from "./e2e/credentials";
import {
  DASHBOARD_PORT,
  IDLE_PORT,
  LOCALES_PORT,
  PORT,
  PROTECTED_PORT,
  RBAC_PORT,
  SYNC_PORT,
  THEME_PORT,
  WIDGETS_PORT,
} from "./e2e/ports";

// E2E drives the example app (examples/basic) with the built SPA through the
// real FastStudio mount, so the production CSP and security headers apply.
// --ephemeral: a throwaway database with deterministic demo data.
// The idle-timeout test also gets its own server, IDLE_PORT: tests/e2e/idle_server.py,
// a test-only launcher that injects an advanceable session clock (never packaged).
// The RBAC test drives examples/rbac (contrib.auth) on RBAC_PORT, also --ephemeral.
// The dashboard test drives a second examples/basic on DASHBOARD_PORT, so the
// other specs' writes never change its numbers. The locale test drives
// tests/e2e/locales_server.py on LOCALES_PORT (three locales, ADR-0025), and
// the theme test tests/e2e/theme_server.py on THEME_PORT (ADR-0026). The sync
// engine test drives examples/sync (ADR-0027) on SYNC_PORT, also --ephemeral.
// The protected-accounts test drives tests/e2e/protected_server.py on
// PROTECTED_PORT (a sign-in notice and one protected account, ADR-0031).
// Specs that are not about signing in reuse one saved session per server
// (e2e/auth.setup.ts, e2e/sessions.ts): every sign-in counts against the
// server's per-client login budget, which tests never loosen.
const ENV = {
  FASTSTUDIO_SECRET_KEY: randomBytes(48).toString("base64url"),
  FASTSTUDIO_EXAMPLE_ADMIN_USERNAME: USERNAME,
  FASTSTUDIO_EXAMPLE_ADMIN_PASSWORD: PASSWORD,
};

export default defineConfig({
  testDir: "./e2e",
  fullyParallel: true,
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 2 : 0,
  reporter: process.env.CI ? [["github"], ["html", { open: "never" }]] : "list",
  use: {
    baseURL: `http://127.0.0.1:${PORT}/admin/`,
    trace: "retain-on-failure",
  },
  projects: [
    // Signs in once per server and saves the session (e2e/sessions.ts).
    { name: "setup", testMatch: /auth\.setup\.ts/, use: { ...devices["Desktop Chrome"] } },
    { name: "chromium", use: { ...devices["Desktop Chrome"] }, dependencies: ["setup"] },
  ],
  webServer: [
    {
      command: `uv run python -m examples.basic --ephemeral --port ${PORT}`,
      cwd: "..",
      url: `http://127.0.0.1:${PORT}/admin/`,
      reuseExistingServer: !process.env.CI,
      env: ENV,
    },
    {
      command: `uv run python -m examples.basic --ephemeral --port ${DASHBOARD_PORT}`,
      cwd: "..",
      url: `http://127.0.0.1:${DASHBOARD_PORT}/admin/`,
      reuseExistingServer: !process.env.CI,
      env: ENV,
    },
    {
      command: `uv run python tests/e2e/idle_server.py --port ${IDLE_PORT}`,
      cwd: "..",
      url: `http://127.0.0.1:${IDLE_PORT}/admin/`,
      reuseExistingServer: !process.env.CI,
      env: ENV,
    },
    {
      command: `uv run python -m examples.rbac --ephemeral --port ${RBAC_PORT}`,
      cwd: "..",
      url: `http://127.0.0.1:${RBAC_PORT}/admin/`,
      reuseExistingServer: !process.env.CI,
      env: ENV,
    },
    {
      command: `uv run python tests/e2e/widgets_server.py --port ${WIDGETS_PORT}`,
      cwd: "..",
      url: `http://127.0.0.1:${WIDGETS_PORT}/admin/`,
      reuseExistingServer: !process.env.CI,
      env: ENV,
    },
    {
      command: `uv run python tests/e2e/locales_server.py --port ${LOCALES_PORT}`,
      cwd: "..",
      url: `http://127.0.0.1:${LOCALES_PORT}/admin/`,
      reuseExistingServer: !process.env.CI,
      env: ENV,
    },
    {
      command: `uv run python tests/e2e/theme_server.py --port ${THEME_PORT}`,
      cwd: "..",
      url: `http://127.0.0.1:${THEME_PORT}/admin/`,
      reuseExistingServer: !process.env.CI,
      env: ENV,
    },
    {
      command: `uv run python -m examples.sync --ephemeral --port ${SYNC_PORT}`,
      cwd: "..",
      url: `http://127.0.0.1:${SYNC_PORT}/admin/`,
      reuseExistingServer: !process.env.CI,
      env: ENV,
    },
    {
      command: `uv run python tests/e2e/protected_server.py --port ${PROTECTED_PORT}`,
      cwd: "..",
      url: `http://127.0.0.1:${PROTECTED_PORT}/admin/`,
      reuseExistingServer: !process.env.CI,
      env: ENV,
    },
  ],
});
