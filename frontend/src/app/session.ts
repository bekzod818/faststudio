import type { QueryClient } from "@tanstack/react-query";

import { forgetSession, queryKeys } from "@/api/hooks";
import { translate } from "@/i18n/locale";
import { toast } from "@/lib/toast";
import { SKIP_GUARD } from "@/lib/unsaved";

/**
 * Strip the router basename (the admin mount, e.g. `/admin`) from a browser
 * pathname. `router.state.location` keeps the basename; `navigate()` expects
 * app paths without it.
 */
export function appPath(pathname: string, basename: string): string {
  const base = basename.replace(/\/+$/u, "");
  if (base === "") return pathname;
  if (pathname === base) return "/";
  if (pathname.startsWith(`${base}/`)) return pathname.slice(base.length);
  return pathname;
}

/** The login route, remembering where to come back to. */
export function loginPath(pathname: string, search = ""): string {
  return `/login?next=${encodeURIComponent(`${pathname}${search}`)}`;
}

/**
 * A password change answering 204 either renewed the session or ended it
 * (the session store failed after the password was committed; ADR-0030 §2,
 * H3). Set after the 204 until the next request settles: if that request is
 * refused (401), the sign-in notice says the password was changed. Kept in
 * memory only and used at most once, so it never colours a later 401.
 */
let passwordJustChanged = false;

/** A password change just answered 204 (see {@link createUnauthorizedHandler}). */
export function notePasswordChanged(): void {
  passwordJustChanged = true;
}

/** The request after the change settled: a later 401 is a plain session end. */
export function clearPasswordChanged(): void {
  passwordJustChanged = false;
}

function takePasswordChanged(): boolean {
  const changed = passwordJustChanged;
  passwordJustChanged = false;
  return changed;
}

interface RouterLike {
  state: { location: { pathname: string; search: string } };
  navigate: (to: string, options: { replace: boolean; state: unknown }) => Promise<void>;
}

/**
 * Called when an API request comes back `401 not_authenticated`. Only a
 * session that ended mid-use is announced; anonymous visitors are sent to the
 * login page by <RequireAuth> without a toast. Right after a password change
 * the notice asks to sign in with the new password.
 */
export function createUnauthorizedHandler(options: {
  queryClient: QueryClient;
  router: () => RouterLike;
  basename: string;
  /** While the in-place sign-in dialog is open, failed reads wait for it. */
  reauthenticating?: () => boolean;
}): () => void {
  return () => {
    const passwordChanged = takePasswordChanged();
    const { queryClient } = options;
    if (queryClient.getQueryData(queryKeys.me) === undefined) return;
    if (options.reauthenticating?.() === true) return;
    forgetSession(queryClient);
    const router = options.router();
    const { pathname, search } = router.state.location;
    const path = appPath(pathname, options.basename);
    if (path === "/login") return;
    const { t } = translate();
    toast.info(passwordChanged ? t("app.passwordChangedSignIn") : t("app.sessionEnded"));
    // Never blocked by an unsaved form: the session is gone, saving cannot work.
    void router.navigate(loginPath(path, search), { replace: true, state: SKIP_GUARD });
  };
}
