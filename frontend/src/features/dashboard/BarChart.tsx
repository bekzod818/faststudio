import type { ChartPoint, WidgetMeta } from "@/api/contract.gen";
import { useI18n } from "@/i18n/locale";

import { barGeometry, displayPointValue, pointHint } from "./chart";
import { ChartFrame } from "./ChartFrame";

/** One bar per point; no bar for a missing value; "Other" in a solid muted colour (3:1). */
export function BarChart({
  widget,
  points,
  summary,
}: {
  widget: WidgetMeta;
  points: readonly ChartPoint[];
  summary: string;
}) {
  const i18n = useI18n();
  const bars = barGeometry(points);
  return (
    <ChartFrame widget={widget} points={points} summary={summary}>
      {bars.map((bar, index) => {
        const point = points[index];
        if (bar.empty || point === undefined) return null;
        return (
          <rect
            key={index}
            data-bar=""
            data-other={String(bar.other)}
            x={bar.x}
            y={bar.y}
            width={bar.width}
            height={bar.height}
            rx={2}
            className={bar.other ? "fill-chart-other" : "fill-primary"}
          >
            <title>{pointHint(point, widget, displayPointValue(point.value, i18n), i18n)}</title>
          </rect>
        );
      })}
    </ChartFrame>
  );
}
