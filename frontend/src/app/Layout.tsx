import { useQueryClient } from "@tanstack/react-query";
import { KeyRound, LogOut, MonitorX } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import {
  Navigate,
  NavLink,
  Outlet,
  useLocation,
  useNavigate,
  useNavigation,
} from "react-router-dom";

import { ApiError } from "@/api/client";
import { forgetSession, useLogout, useMe, useMeta, useSignOutEverywhere } from "@/api/hooks";
import { modelIcon } from "@/app/icons";
import { useHeadingFocus } from "@/app/page";
import { PageLoading } from "@/app/RouteError";
import { Brand } from "@/app/theme/Brand";
import { ThemeToggle } from "@/app/theme/ThemeToggle";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { useI18n, useTitle } from "@/i18n/locale";
import { LocaleSwitcher } from "@/i18n/LocaleSwitcher";
import { useConfig } from "@/lib/config-context";
import { toast } from "@/lib/toast";
import { SKIP_GUARD, hasUnsavedChanges } from "@/lib/unsaved";
import { cn } from "@/lib/utils";

/**
 * Navigation state of a confirmed sign-out. One object, so `<Navigate>` (whose
 * effect depends on it) does not navigate again on every render.
 */
const SIGNED_OUT = { ...SKIP_GUARD, signedOut: true } as const;

/** The skip link's target. */
const MAIN_ID = "fs-main";

export function Layout() {
  const config = useConfig();
  const { t } = useI18n();
  const title = useTitle(config);
  const me = useMe();
  const meta = useMeta();
  const logout = useLogout();
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const navigation = useNavigation();
  const [confirmSignOut, setConfirmSignOut] = useState(false);
  const signOutEverywhere = useSignOutEverywhere();
  const [confirmEverywhere, setConfirmEverywhere] = useState(false);

  const location = useLocation();
  const mainRef = useRef<HTMLElement>(null);
  useHeadingFocus(location.pathname, mainRef);
  // Once the session has ended, nothing of it is shown (the layout renders a
  // loading state) and its cache is dropped only once this layout is gone.
  // The navigation renders in a transition, so it can finish before the
  // layout unmounts; dropping the cache earlier would make the layout's own
  // queries (me, meta) render again and fetch with no session (401).
  const sessionEnded = useRef(false);
  const [signingOut, setSigningOut] = useState(false);
  // The location the sign-out started from, recorded once its navigation
  // settled: a different one shown after that means another navigation (a
  // back button) replaced it.
  const [leftFrom, setLeftFrom] = useState<string | null>(null);
  useEffect(
    () => () => {
      if (sessionEnded.current) forgetSession(queryClient);
    },
    [queryClient],
  );

  const leave = async () => {
    sessionEnded.current = true;
    setSigningOut(true);
    try {
      // signedOut: the login page must not bounce us back (cache cleared on unmount).
      // SKIP_GUARD: a confirmed sign-out always reaches the login page.
      await navigate("/login", { replace: true, state: SIGNED_OUT });
    } catch {
      forgetSession(queryClient); // the layout stays: nothing of the session may remain
    }
    setLeftFrom(location.key);
  };

  // Another navigation replaced the sign-out one: go to login again.
  const interrupted = leftFrom !== null && navigation.state === "idle" && location.key !== leftFrom;

  const signOut = () => {
    if (hasUnsavedChanges() && !confirmSignOut) {
      setConfirmSignOut(true);
      return;
    }
    setConfirmSignOut(false);
    logout.mutate(undefined, {
      onSuccess: () => void leave(),
      onError: (error) => {
        // An already-expired session is handled by the unauthorized handler.
        if (error instanceof ApiError && error.code === "not_authenticated") return;
        toast.error(t("account.signOutFailed"));
      },
    });
  };

  const endEverySession = () => {
    signOutEverywhere.mutate(undefined, {
      onSuccess: () => {
        setConfirmEverywhere(false);
        toast.success(t("account.signedOutEverywhere"));
        void leave();
      },
      onError: (error) => {
        setConfirmEverywhere(false);
        if (error instanceof ApiError && error.code === "not_authenticated") return;
        // ADR-0031 §2: a protected account; the server's localized refusal says why.
        if (error instanceof ApiError && error.code === "protected_account") {
          toast.error(error.message);
          return;
        }
        toast.error(t("account.signOutEverywhereFailed"));
      },
    });
  };

  if (signingOut) {
    return (
      <>
        {interrupted && <Navigate to="/login" replace state={SIGNED_OUT} />}
        <PageLoading />
      </>
    );
  }

  return (
    <div className="flex min-h-screen flex-col md:flex-row">
      {/* First in the tab order (#157). Focus is moved by script: a hash change
          would go through the router and add a history entry. */}
      <a
        href={`#${MAIN_ID}`}
        onClick={(event) => {
          event.preventDefault();
          mainRef.current?.focus();
        }}
        className="sr-only focus:not-sr-only focus:fixed focus:top-2 focus:left-2 focus:z-50 focus:rounded-md focus:bg-background focus:px-3 focus:py-2 focus:text-sm focus:font-medium focus:text-foreground focus:shadow-md focus:outline-none focus:ring-2 focus:ring-ring"
      >
        {t("app.skipToContent")}
      </a>
      <aside className="border-b border-border bg-muted/40 md:w-60 md:border-r md:border-b-0">
        <div className="p-4 text-lg font-semibold">
          <NavLink to="/">
            <Brand title={title} logoClassName="h-8" />
          </NavLink>
        </div>
        <nav
          aria-label={t("app.models")}
          className="flex gap-1 overflow-x-auto px-2 pb-2 md:flex-col"
        >
          {meta.data?.models.map((model) => {
            const Icon = modelIcon(model.icon);
            return (
              <NavLink
                key={model.identity}
                to={`/models/${encodeURIComponent(model.identity)}`}
                className={({ isActive }) =>
                  cn(
                    "flex items-center gap-2 rounded-md px-3 py-2 text-sm hover:bg-muted",
                    isActive && "bg-muted font-medium",
                  )
                }
              >
                <Icon aria-hidden className="size-4" />
                {model.name_plural}
              </NavLink>
            );
          })}
        </nav>
      </aside>
      <div className="flex flex-1 flex-col">
        <header className="flex items-center justify-end gap-2 border-b border-border px-4 py-2">
          <span className="text-sm text-muted-foreground">{me.data?.user.username}</span>
          {meta.data?.capabilities.change_password === true && (
            <NavLink
              to="/account/password"
              className="inline-flex items-center gap-1 rounded-md px-2 py-1 text-sm hover:bg-muted"
            >
              <KeyRound aria-hidden className="size-4" />
              {t("account.changePassword")}
            </NavLink>
          )}
          <LocaleSwitcher />
          <ThemeToggle />
          {meta.data?.capabilities.sign_out_everywhere === true && (
            <Button
              variant="ghost"
              size="sm"
              onClick={() => {
                setConfirmEverywhere(true);
              }}
              disabled={signOutEverywhere.isPending}
            >
              <MonitorX aria-hidden className="size-4" />
              {t("account.signOutEverywhere")}
            </Button>
          )}
          <Button variant="ghost" size="sm" onClick={signOut} disabled={logout.isPending}>
            <LogOut aria-hidden className="size-4" />
            {t("account.signOut")}
          </Button>
        </header>
        {navigation.state === "loading" && (
          <div
            role="progressbar"
            aria-label={t("app.loadingPage")}
            className="h-0.5 w-full animate-pulse bg-primary"
          />
        )}
        <main
          id={MAIN_ID}
          ref={mainRef}
          tabIndex={-1}
          className="flex-1 p-6 focus:outline-none"
          aria-busy={navigation.state === "loading"}
        >
          <Outlet />
        </main>
        <ConfirmDialog
          open={confirmSignOut}
          title={t("account.signOutConfirm")}
          description={t("account.signOutUnsaved")}
          confirmLabel={t("account.signOut")}
          cancelLabel={t("common.stay")}
          destructive
          onConfirm={signOut}
          onCancel={() => {
            setConfirmSignOut(false);
          }}
        />
        <ConfirmDialog
          open={confirmEverywhere}
          title={t("account.signOutEverywhereConfirm")}
          description={
            hasUnsavedChanges()
              ? t("account.signOutEverywhereUnsaved")
              : t("account.signOutEverywhereText")
          }
          confirmLabel={t("account.signOutEverywhere")}
          destructive
          busy={signOutEverywhere.isPending}
          onConfirm={endEverySession}
          onCancel={() => {
            setConfirmEverywhere(false);
          }}
        />
        {meta.data?.show_powered_by !== false && (
          <footer className="px-6 py-3 text-xs text-muted-foreground">{t("app.poweredBy")}</footer>
        )}
      </div>
    </div>
  );
}
