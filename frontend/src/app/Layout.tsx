import { KeyRound, LogOut, MonitorX } from "lucide-react";
import { useState } from "react";
import { NavLink, Outlet, useNavigate, useNavigation } from "react-router-dom";

import { ApiError } from "@/api/client";
import { useForgetSession, useLogout, useMe, useMeta, useSignOutEverywhere } from "@/api/hooks";
import { modelIcon } from "@/app/icons";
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

export function Layout() {
  const config = useConfig();
  const { t } = useI18n();
  const title = useTitle(config);
  const me = useMe();
  const meta = useMeta();
  const logout = useLogout();
  const forgetSession = useForgetSession();
  const navigate = useNavigate();
  const navigation = useNavigation();
  const [confirmSignOut, setConfirmSignOut] = useState(false);
  const signOutEverywhere = useSignOutEverywhere();
  const [confirmEverywhere, setConfirmEverywhere] = useState(false);

  const leave = async () => {
    try {
      // signedOut: the login page must not bounce us back (cache cleared next).
      // SKIP_GUARD: a confirmed sign-out always reaches the login page.
      await navigate("/login", { replace: true, state: { ...SKIP_GUARD, signedOut: true } });
    } finally {
      forgetSession();
    }
  };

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
        toast.error(t("account.signOutEverywhereFailed"));
      },
    });
  };

  return (
    <div className="flex min-h-screen flex-col md:flex-row">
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
        <main className="flex-1 p-6" aria-busy={navigation.state === "loading"}>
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
