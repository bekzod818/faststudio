import { PageHeading } from "@/app/PageHeading";
import { useI18n } from "@/i18n/locale";

export function NotFoundPage() {
  const { t } = useI18n();
  return (
    <section>
      <PageHeading>{t("app.notFound")}</PageHeading>
      <p className="mt-2 text-muted-foreground">{t("app.notFoundText")}</p>
    </section>
  );
}
