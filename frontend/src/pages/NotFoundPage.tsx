import { useI18n } from "@/i18n/locale";

export function NotFoundPage() {
  const { t } = useI18n();
  return (
    <section>
      <h1 className="text-2xl font-semibold">{t("app.notFound")}</h1>
      <p className="mt-2 text-muted-foreground">{t("app.notFoundText")}</p>
    </section>
  );
}
