import { useI18n } from "@/i18n/locale";

/**
 * Shown for models missing from /meta and for `403 forbidden` answers. The
 * SPA cannot tell a model that does not exist from one the admin may not
 * view (/meta lists only viewable models), so the page says both.
 */
export function NoAccessPage() {
  const { t } = useI18n();
  return (
    <section>
      <h1 className="text-2xl font-semibold">{t("app.noAccess")}</h1>
      <p className="mt-2 text-muted-foreground">{t("app.noAccessText")}</p>
    </section>
  );
}
