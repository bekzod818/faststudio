/**
 * Pure chart helpers: labels, scales, geometry and the accessible summary.
 * The SVG components only place what these return (ADR-0024 §8).
 */
import type { ChartData, ChartPoint, WidgetMeta } from "@/api/contract.gen";

import { translate } from "@/i18n/locale";
import type { Translator } from "@/i18n/translate";

import { type Bucket, formatBucket, formatNumber } from "./format";

/** The SVG's coordinate system; it scales to the card's width. */
export const VIEW = { width: 600, height: 260 } as const;
export const PLOT = { left: 64, right: 12, top: 12, bottom: 56 } as const;
export const PLOT_WIDTH = VIEW.width - PLOT.left - PLOT.right;
export const PLOT_HEIGHT = VIEW.height - PLOT.top - PLOT.bottom;
/** A few bars stay bar-shaped. */
const MAX_BAR_WIDTH = 72;

/** A value as a number for geometry only; null (and anything unparseable) is a gap. */
export function numeric(value: ChartPoint["value"]): number | null {
  if (value === null) return null;
  const number = typeof value === "number" ? value : Number(value);
  return Number.isFinite(number) ? number : null;
}

/**
 * A point's display label. The remainder is "Other" (told apart from the
 * "(none)" group, which also has key null, by `other`); date buckets are
 * formatted from their ISO key.
 */
export function pointLabel(
  point: ChartPoint,
  bucket: Bucket | null | undefined,
  { t, locale }: Translator = translate(),
  style: "short" | "long" = "long",
): string {
  if (point.other) return t("dashboard.remainder");
  if (bucket != null && typeof point.key === "string") {
    return formatBucket(point.key, bucket, style, locale);
  }
  return point.label;
}

/** The value axis: always includes zero, never empty. */
export function valueRange(points: readonly ChartPoint[]): { low: number; high: number } {
  let low = 0;
  let high = 0;
  for (const point of points) {
    const value = numeric(point.value);
    if (value === null) continue;
    low = Math.min(low, value);
    high = Math.max(high, value);
  }
  if (high === low) high = low + 1;
  return { low, high };
}

function scaleY(range: { low: number; high: number }): (value: number) => number {
  return (value) => PLOT.top + (PLOT_HEIGHT * (range.high - value)) / (range.high - range.low);
}

/** The horizontal centre of point `index` of `count`. */
export function centerX(index: number, count: number): number {
  return PLOT.left + (PLOT_WIDTH / count) * (index + 0.5);
}

/** The y coordinate of a value on the chart's axis. */
export function yOf(points: readonly ChartPoint[], value: number): number {
  return scaleY(valueRange(points))(value);
}

export interface Bar {
  x: number;
  y: number;
  width: number;
  height: number;
  /** No value: no bar is drawn. */
  empty: boolean;
  other: boolean;
}

export function barGeometry(points: readonly ChartPoint[]): Bar[] {
  const y = scaleY(valueRange(points));
  const band = PLOT_WIDTH / Math.max(points.length, 1);
  const width = Math.min(band * 0.7, MAX_BAR_WIDTH);
  const zero = y(0);
  return points.map((point, index) => {
    const value = numeric(point.value);
    const x = PLOT.left + band * index + (band - width) / 2;
    if (value === null) {
      return { x, y: zero, width, height: 0, empty: true, other: point.other };
    }
    const top = y(value);
    return {
      x,
      y: Math.min(top, zero),
      width,
      height: Math.abs(zero - top),
      empty: false,
      other: point.other,
    };
  });
}

export interface Line {
  /** `points` attributes of polylines: consecutive values; a null value breaks the line. */
  segments: string[];
  /** One marker per value (a lone value between gaps is only a marker). */
  markers: { x: number; y: number; index: number }[];
}

export function lineGeometry(points: readonly ChartPoint[]): Line {
  const y = scaleY(valueRange(points));
  const segments: string[] = [];
  const markers: Line["markers"] = [];
  let current: string[] = [];
  const flush = () => {
    if (current.length > 1) segments.push(current.join(" "));
    current = [];
  };
  points.forEach((point, index) => {
    const value = numeric(point.value);
    if (value === null) {
      flush();
      return;
    }
    const marker = { x: round(centerX(index, points.length)), y: round(y(value)), index };
    markers.push(marker);
    current.push(`${String(marker.x)},${String(marker.y)}`);
  });
  flush();
  return { segments, markers };
}

function round(value: number): number {
  return Math.round(value * 100) / 100;
}

/** Which tick labels to draw so that at most `max` fit under the axis. */
export function labelStep(count: number, max = 8): number {
  return Math.max(1, Math.ceil(count / max));
}

/** Long category labels are shortened under the axis (the table has them in full). */
export function shorten(label: string, max = 14): string {
  const chars = Array.from(label);
  return chars.length > max ? `${chars.slice(0, max - 1).join("")}…` : label;
}

/** A chart value for display: exact digits, or null when there is none. */
export function displayPointValue(
  value: ChartPoint["value"],
  { locale }: Translator = translate(),
): string | null {
  return value === null ? null : formatNumber(value, locale);
}

/** The `aria-label` of a chart: what a sighted user reads off it. */
export function chartSummary(
  widget: WidgetMeta,
  data: ChartData,
  i18n: Translator = translate(),
): string {
  const { t, plural } = i18n;
  const head = t("dashboard.chart.head", {
    kind: widget.chart_kind === "line" ? t("dashboard.chart.line") : t("dashboard.chart.bar"),
    value: widget.value_label ?? t("dashboard.count"),
    group: widget.group_label ?? t("dashboard.chart.group"),
  });
  const valued = data.points.filter((point) => numeric(point.value) !== null);
  if (valued.length === 0) return t("dashboard.chart.noData", { head });
  let highest = valued[0] as ChartPoint;
  let lowest = highest;
  for (const point of valued) {
    const value = numeric(point.value) as number;
    if (value > (numeric(highest.value) as number)) highest = point;
    if (value < (numeric(lowest.value) as number)) lowest = point;
  }
  const describe = (point: ChartPoint) =>
    t("dashboard.chart.at", {
      value: displayPointValue(point.value, i18n) ?? "",
      label: pointLabel(point, widget.bucket, i18n),
    });
  const count = data.points.length;
  const parts = [plural("dashboard.chart.points", count, { head })];
  if (numeric(highest.value) === numeric(lowest.value)) {
    parts.push(t("dashboard.chart.every", { value: displayPointValue(highest.value, i18n) ?? "" }));
  } else {
    parts.push(
      t("dashboard.chart.highest", { point: describe(highest) }),
      t("dashboard.chart.lowest", { point: describe(lowest) }),
    );
  }
  const missing = count - valued.length;
  if (missing > 0) parts.push(t("dashboard.chart.missing", { count: missing }));
  if (data.truncated) parts.push(t("dashboard.chart.truncated"));
  return parts.join(" ");
}

/** A hover hint for one point (assistive technology uses the summary and the table). */
export function pointHint(
  point: ChartPoint,
  widget: WidgetMeta,
  value: string | null,
  i18n: Translator = translate(),
): string {
  return i18n.t("dashboard.chart.hint", {
    label: pointLabel(point, widget.bucket, i18n),
    value: value ?? i18n.t("dashboard.chart.noValue"),
  });
}

/** Whether a chart has anything to draw. */
export function hasValues(points: readonly ChartPoint[]): boolean {
  return points.some((point) => numeric(point.value) !== null);
}
