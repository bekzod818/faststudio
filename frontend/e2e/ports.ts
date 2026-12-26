/** Port of the example app used by most specs. */
export const PORT = "4173";
/** Port of tests/e2e/idle_server.py (idle timeout, advanceable session clock). */
export const IDLE_PORT = "4174";
/** Port of examples/rbac (contrib.auth users, groups and permissions). */
export const RBAC_PORT = "4175";
/** Port of tests/e2e/widgets_server.py (widget hints and the TIME adapter). */
export const WIDGETS_PORT = "4176";
/**
 * A second examples/basic for the dashboard spec, so the other specs' writes
 * never change the numbers its widgets show.
 */
export const DASHBOARD_PORT = "4177";
/** Port of tests/e2e/locales_server.py (three locales, host labels per locale). */
export const LOCALES_PORT = "4178";
/** Port of tests/e2e/theme_server.py (colors, font, favicon and SVG logos, ADR-0026). */
export const THEME_PORT = "4179";
/** Port of examples/sync (a sync SQLAlchemy engine shared with the host app, ADR-0027). */
export const SYNC_PORT = "4180";
/** Port of examples/rbac for the README demo recording (playwright.demo.config.ts). */
export const DEMO_PORT = "4181";
/** Port of tests/e2e/protected_server.py (a sign-in notice and a protected account, ADR-0031). */
export const PROTECTED_PORT = "4182";
