import { useId } from "react";

import type { WidgetData, WidgetMeta } from "@/api/contract.gen";
import { useWidgetData } from "@/api/hooks";
import { Card } from "@/components/ui/card";
import { useI18n } from "@/i18n/locale";
import { cn } from "@/lib/utils";

import { ChartWidget } from "./ChartWidget";
import { MetricWidget } from "./MetricWidget";
import { RecordsWidget } from "./RecordsWidget";

/**
 * One widget: its title and its own request, with loading, error and empty
 * states of its own, so one failing widget never hides the others.
 */
export function WidgetCard({ widget, className }: { widget: WidgetMeta; className?: string }) {
  const headingId = useId();
  const query = useWidgetData(widget.id);
  const { t } = useI18n();
  return (
    <Card
      as="section"
      aria-labelledby={headingId}
      className={cn("flex min-w-0 flex-col gap-3 p-4", className)}
    >
      <h2 id={headingId} className="text-sm font-medium text-muted-foreground">
        {widget.title}
      </h2>
      {query.isPending ? (
        <p role="status" className="text-sm text-muted-foreground">
          {t("common.loading")}
        </p>
      ) : query.isError ? (
        <p role="alert" className="text-sm text-destructive">
          {t("dashboard.widgetFailed")}
        </p>
      ) : (
        <WidgetBody widget={widget} data={query.data} />
      )}
    </Card>
  );
}

function WidgetBody({ widget, data }: { widget: WidgetMeta; data: WidgetData }) {
  switch (data.kind) {
    case "metric":
      return <MetricWidget value={data.value} />;
    case "records":
      return <RecordsWidget widget={widget} rows={data.rows} />;
    case "chart":
      return <ChartWidget widget={widget} data={data} />;
  }
}
