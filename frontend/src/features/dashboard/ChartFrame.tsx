import type { ReactNode } from "react";

import type { ChartPoint, WidgetMeta } from "@/api/contract.gen";
import { useI18n } from "@/i18n/locale";
import type { Locale } from "@/i18n/types";

import {
  PLOT,
  PLOT_HEIGHT,
  PLOT_WIDTH,
  VIEW,
  centerX,
  labelStep,
  pointLabel,
  shorten,
  valueRange,
  yOf,
} from "./chart";

const FONT = 11;
const compactFormats = new Map<Locale, Intl.NumberFormat>();

/** One compact formatter per locale (axis ticks). */
function compactFormat(locale: Locale): Intl.NumberFormat {
  let format = compactFormats.get(locale);
  if (format === undefined) {
    format = new Intl.NumberFormat(locale, { notation: "compact" });
    compactFormats.set(locale, format);
  }
  return format;
}

/**
 * The SVG around a chart: axes, value ticks, group labels and axis titles.
 * Presentation attributes and CSS classes only, never `style` (strict CSP).
 * Its text is for sighted users; assistive technology reads `summary`.
 */
export function ChartFrame({
  widget,
  points,
  summary,
  children,
}: {
  widget: WidgetMeta;
  points: readonly ChartPoint[];
  summary: string;
  children: ReactNode;
}) {
  const i18n = useI18n();
  const compact = compactFormat(i18n.locale);
  const { low, high } = valueRange(points);
  // Distinct values only: an all-negative or all-zero series has `high` 0.
  const ticks = [...new Set(low < 0 ? [low, 0, high] : [0, high])];
  const step = labelStep(points.length);
  const baseline = PLOT.top + PLOT_HEIGHT;
  return (
    <svg
      role="img"
      aria-label={summary}
      viewBox={`0 0 ${String(VIEW.width)} ${String(VIEW.height)}`}
      className="h-auto w-full overflow-visible"
    >
      {ticks.map((tick) => (
        <g key={tick} data-tick>
          <line
            x1={PLOT.left}
            x2={PLOT.left + PLOT_WIDTH}
            y1={yOf(points, tick)}
            y2={yOf(points, tick)}
            className={tick === 0 ? "stroke-border" : "stroke-border/60"}
            strokeDasharray={tick === 0 ? undefined : "4 4"}
          />
          <text
            x={PLOT.left - 6}
            y={yOf(points, tick) + 4}
            textAnchor="end"
            fontSize={FONT}
            className="fill-muted-foreground tabular-nums"
          >
            {compact.format(tick)}
          </text>
        </g>
      ))}
      {children}
      {points.map((point, index) =>
        index % step === 0 ? (
          <text
            key={index}
            x={centerX(index, points.length)}
            y={baseline + 16}
            textAnchor="middle"
            fontSize={FONT}
            className={point.other ? "fill-muted-foreground italic" : "fill-muted-foreground"}
          >
            {shorten(pointLabel(point, widget.bucket, i18n, "short"))}
          </text>
        ) : null,
      )}
      <text
        x={PLOT.left + PLOT_WIDTH / 2}
        y={VIEW.height - 6}
        textAnchor="middle"
        fontSize={FONT}
        className="fill-foreground font-medium"
      >
        {widget.group_label ?? ""}
      </text>
      <text
        transform="rotate(-90)"
        x={-(PLOT.top + PLOT_HEIGHT / 2)}
        y={14}
        textAnchor="middle"
        fontSize={FONT}
        className="fill-foreground font-medium"
      >
        {widget.value_label ?? i18n.t("dashboard.count")}
      </text>
    </svg>
  );
}
