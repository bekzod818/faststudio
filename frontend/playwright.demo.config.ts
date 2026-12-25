import { randomBytes } from "node:crypto";

import { defineConfig, devices } from "@playwright/test";

import { DEMO_PORT } from "./e2e/ports";

// Records the README demo of examples/rbac (scripts/record_demo_gif.py turns
// the video into docs/assets/demo-rbac.gif). Not part of the E2E suite:
// `pnpm test:e2e` uses playwright.config.ts, whose testDir is ./e2e.
// The config is loaded again in the worker: keep one password in the
// environment the worker inherits.
process.env.FASTSTUDIO_DEMO_PASSWORD ??= randomBytes(18).toString("base64url");
export const DEMO_USERNAME = "admin";
export const DEMO_PASSWORD = process.env.FASTSTUDIO_DEMO_PASSWORD;

export default defineConfig({
  testDir: "./demo",
  testMatch: /\.demo\.ts$/,
  outputDir: "./demo-results",
  workers: 1,
  reporter: "list",
  use: {
    ...devices["Desktop Chrome"],
    baseURL: `http://127.0.0.1:${DEMO_PORT}/admin/`,
    viewport: { width: 1280, height: 760 },
    colorScheme: "light",
    video: { mode: "on", size: { width: 1280, height: 760 } },
  },
  webServer: {
    command: `uv run python -m examples.rbac --ephemeral --port ${DEMO_PORT}`,
    cwd: "..",
    url: `http://127.0.0.1:${DEMO_PORT}/admin/`,
    reuseExistingServer: false,
    env: {
      FASTSTUDIO_SECRET_KEY: randomBytes(48).toString("base64url"),
      FASTSTUDIO_EXAMPLE_ADMIN_USERNAME: DEMO_USERNAME,
      FASTSTUDIO_EXAMPLE_ADMIN_PASSWORD: DEMO_PASSWORD,
    },
  },
});
