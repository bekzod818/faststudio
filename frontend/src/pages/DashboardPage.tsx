import { Link } from "react-router-dom";

import type { MetaResponse } from "@/api/contract.gen";
import { useMeta } from "@/api/hooks";
import { modelIcon } from "@/app/icons";
import { PageHeading } from "@/app/PageHeading";
import { Card, CardHeader, CardTitle } from "@/components/ui/card";
import { DashboardWidgets } from "@/features/dashboard/DashboardWidgets";
import { useI18n } from "@/i18n/locale";

export function DashboardPage() {
  const { t } = useI18n();
  return (
    <section>
      <PageHeading className="mb-4">{t("dashboard.title")}</PageHeading>
      <DashboardBody />
    </section>
  );
}

function DashboardBody() {
  const meta = useMeta();
  const { t } = useI18n();
  if (meta.isPending) return <p role="status">{t("common.loading")}</p>;
  if (meta.isError) return <p role="alert">{t("dashboard.modelsFailed")}</p>;
  const widgets = meta.data.dashboard ?? [];
  return (
    <>
      {widgets.length > 0 ? (
        <>
          <DashboardWidgets widgets={widgets} />
          {/* Its own heading, so heading navigation tells widgets from models. */}
          <section aria-labelledby="dashboard-models" className="mt-8">
            <h2 id="dashboard-models" className="mb-4 text-lg font-semibold">
              {t("dashboard.models")}
            </h2>
            <ModelGrid models={meta.data.models} heading="h3" />
          </section>
        </>
      ) : (
        <ModelGrid models={meta.data.models} heading="h2" />
      )}
    </>
  );
}

function ModelGrid({ models, heading }: { models: MetaResponse["models"]; heading: "h2" | "h3" }) {
  const { rich } = useI18n();
  if (models.length === 0) {
    return <p>{rich("dashboard.noModels", { code: <code>admin.register(...)</code> })}</p>;
  }
  return (
    <ul className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
      {models.map((model) => {
        const Icon = modelIcon(model.icon);
        return (
          <li key={model.identity}>
            <Link to={`/models/${encodeURIComponent(model.identity)}`} className="block">
              <Card className="transition-colors hover:bg-muted">
                <CardHeader className="flex-row items-center gap-3">
                  <Icon aria-hidden className="size-5" />
                  <CardTitle as={heading}>{model.name_plural}</CardTitle>
                </CardHeader>
              </Card>
            </Link>
          </li>
        );
      })}
    </ul>
  );
}
