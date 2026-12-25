import { useState } from "react";

import type { ChartData, WidgetMeta } from "@/api/contract.gen";
import { Button } from "@/components/ui/button";
import { useI18n } from "@/i18n/locale";

import { BarChart } from "./BarChart";
import { chartSummary, hasValues } from "./chart";
import { ChartTable } from "./ChartTable";
import { LineChart } from "./LineChart";

/** A chart with its "Show as table" toggle and, if categories were dropped, a note. */
export function ChartWidget({ widget, data }: { widget: WidgetMeta; data: ChartData }) {
  const [asTable, setAsTable] = useState(false);
  const i18n = useI18n();
  const { t } = i18n;
  if (!hasValues(data.points)) {
    return <p className="text-sm text-muted-foreground">{t("dashboard.noData")}</p>;
  }
  const summary = chartSummary(widget, data, i18n);
  const Chart = widget.chart_kind === "line" ? LineChart : BarChart;
  return (
    <div className="flex min-w-0 flex-col gap-3">
      {asTable ? (
        <ChartTable widget={widget} data={data} />
      ) : (
        <Chart widget={widget} points={data.points} summary={summary} />
      )}
      <div className="flex flex-wrap items-center justify-between gap-2">
        {data.truncated ? (
          <p className="text-xs text-muted-foreground">{t("dashboard.topOnly")}</p>
        ) : (
          <span />
        )}
        <Button
          variant="outline"
          size="sm"
          aria-pressed={asTable}
          // Each toggle names its chart (#159); the visible text comes first (WCAG 2.5.3).
          aria-label={t("dashboard.showTableFor", { title: widget.title })}
          onClick={() => {
            setAsTable((shown) => !shown);
          }}
        >
          {t("dashboard.showTable")}
        </Button>
      </div>
    </div>
  );
}
