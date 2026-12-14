import { fileURLToPath } from "node:url";

/**
 * Sessions saved by auth.setup.ts, one per server (gitignored; throwaway
 * servers and credentials only). Every sign-in counts against a server's
 * per-client login budget (30 per 15 minutes, never loosened for tests), so
 * specs that are not about signing in reuse a saved session with
 * `test.use({ storageState: ... })` and `watchSignedIn`; only specs that test
 * the sign-in flow itself sign in. Retries then cost no sign-in either.
 * Tests that end a session (sign out, password changes) sign in on their own,
 * so a server with a session store could never revoke the shared one.
 */
export const SESSION = authFile("basic.json");
/** The session of the second examples/basic, on DASHBOARD_PORT. */
export const DASHBOARD_SESSION = authFile("dashboard.json");

/** frontend/playwright/.auth/<name>, wherever Playwright is started from. */
function authFile(name: string): string {
  return fileURLToPath(new URL(`../playwright/.auth/${name}`, import.meta.url));
}
