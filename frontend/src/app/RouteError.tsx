import { isRouteErrorResponse, useRouteError } from "react-router-dom";

import { PageHeading } from "@/app/PageHeading";
import { Button } from "@/components/ui/button";
import { useI18n } from "@/i18n/locale";

/**
 * Shown when a page fails to render or its code chunk cannot be loaded. The
 * usual cause of the latter is a tab opened before FastStudio was upgraded:
 * its old chunk names no longer exist, and a reload fetches the new ones.
 */
export function RouteError() {
  const { t } = useI18n();
  const error = useRouteError();
  const notFound = isRouteErrorResponse(error) && error.status === 404;
  return (
    <section role="alert" className="flex flex-col items-start gap-3">
      <PageHeading>{notFound ? t("app.notFound") : t("app.loadFailed")}</PageHeading>
      {!notFound && (
        <>
          <p className="text-muted-foreground">{t("app.loadFailedHint")}</p>
          <Button
            onClick={() => {
              window.location.reload();
            }}
          >
            {t("common.reload")}
          </Button>
        </>
      )}
    </section>
  );
}

export function PageLoading() {
  const { t } = useI18n();
  return (
    <p role="status" className="p-8 text-muted-foreground">
      {t("common.loading")}
    </p>
  );
}
