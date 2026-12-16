import type { ChartPoint, WidgetMeta } from "@/api/contract.gen";
import { useI18n } from "@/i18n/locale";

import { displayPointValue, lineGeometry, pointHint } from "./chart";
import { ChartFrame } from "./ChartFrame";

/** A polyline over date buckets; a missing value breaks the line. */
export function LineChart({
  widget,
  points,
  summary,
}: {
  widget: WidgetMeta;
  points: readonly ChartPoint[];
  summary: string;
}) {
  const i18n = useI18n();
  const line = lineGeometry(points);
  return (
    <ChartFrame widget={widget} points={points} summary={summary}>
      {line.segments.map((segment) => (
        <polyline
          key={segment}
          points={segment}
          fill="none"
          strokeWidth={2}
          strokeLinejoin="round"
          strokeLinecap="round"
          className="stroke-primary"
        />
      ))}
      {line.markers.map((marker) => {
        const point = points[marker.index];
        return (
          <circle
            key={marker.index}
            data-marker=""
            cx={marker.x}
            cy={marker.y}
            r={3}
            className="fill-card stroke-primary"
            strokeWidth={2}
          >
            {point === undefined ? null : (
              <title>{pointHint(point, widget, displayPointValue(point.value, i18n), i18n)}</title>
            )}
          </circle>
        );
      })}
    </ChartFrame>
  );
}
