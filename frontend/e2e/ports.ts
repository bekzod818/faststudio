/** Port of the example app used by most specs. */
export const PORT = "4173";
/** Port of tests/e2e/idle_server.py (idle timeout, advanceable session clock). */
export const IDLE_PORT = "4174";
/** Port of examples/rbac (contrib.auth users, groups and permissions). */
export const RBAC_PORT = "4175";
/** Port of tests/e2e/widgets_server.py (widget hints and the TIME adapter). */
export const WIDGETS_PORT = "4176";
/**
 * A second examples/basic for the dashboard spec: every sign-in counts against
 * a server's per-client login budget (30 per 15 minutes), which the specs on
 * PORT already use up.
 */
export const DASHBOARD_PORT = "4177";
