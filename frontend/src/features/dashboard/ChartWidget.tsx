import { useState } from "react";

import type { ChartData, WidgetMeta } from "@/api/contract.gen";
import { Button } from "@/components/ui/button";

import { BarChart } from "./BarChart";
import { chartSummary, hasValues } from "./chart";
import { ChartTable } from "./ChartTable";
import { LineChart } from "./LineChart";

/** A chart with its "Show as table" toggle and, if categories were dropped, a note. */
export function ChartWidget({ widget, data }: { widget: WidgetMeta; data: ChartData }) {
  const [asTable, setAsTable] = useState(false);
  if (!hasValues(data.points)) {
    return <p className="text-sm text-muted-foreground">No data yet.</p>;
  }
  const summary = chartSummary(widget, data);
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
          <p className="text-xs text-muted-foreground">Only the top categories are shown.</p>
        ) : (
          <span />
        )}
        <Button
          variant="outline"
          size="sm"
          aria-pressed={asTable}
          onClick={() => {
            setAsTable((shown) => !shown);
          }}
        >
          Show as table
        </Button>
      </div>
    </div>
  );
}
