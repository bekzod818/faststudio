import type { ChartPoint, WidgetMeta } from "@/api/contract.gen";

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
              <title>{pointHint(point, widget, displayPointValue(point.value))}</title>
            )}
          </circle>
        );
      })}
    </ChartFrame>
  );
}
