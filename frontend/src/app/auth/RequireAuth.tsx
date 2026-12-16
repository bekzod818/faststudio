import { Navigate, Outlet, useLocation } from "react-router-dom";

import { ApiError } from "@/api/client";
import { useMe } from "@/api/hooks";
import { loginPath } from "@/app/session";
import { useI18n } from "@/i18n/locale";
import { SKIP_GUARD } from "@/lib/unsaved";

/** Render child routes for a signed-in admin; otherwise go to login with `next`. */
export function RequireAuth() {
  const location = useLocation();
  const me = useMe();
  const { t } = useI18n();
  if (me.isPending) {
    return (
      <p role="status" className="p-8 text-muted-foreground">
        {t("common.loading")}
      </p>
    );
  }
  if (me.isError) {
    if (me.error instanceof ApiError && me.error.code === "not_authenticated") {
      return (
        <Navigate to={loginPath(location.pathname, location.search)} replace state={SKIP_GUARD} />
      );
    }
    return (
      <p role="alert" className="p-8 text-destructive">
        {t("app.sessionLoadFailed")}
      </p>
    );
  }
  return <Outlet />;
}
