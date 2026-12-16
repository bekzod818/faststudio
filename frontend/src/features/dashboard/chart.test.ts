import type { ChartPoint, WidgetMeta } from "@/api/contract.gen";

import { translatorFor } from "@/i18n/translate";

import { barGeometry, chartSummary, lineGeometry, numeric, pointLabel, valueRange } from "./chart";

function point(
  key: ChartPoint["key"],
  value: ChartPoint["value"],
  label = String(key),
): ChartPoint {
  return { key, label, value, other: false };
}

/** The value, or a test failure when it is missing. */
function present<T>(value: T | null | undefined): T {
  if (value === null || value === undefined) throw new Error("expected a value");
  return value;
}

const OTHER: ChartPoint = { key: null, label: "Other", value: 4, other: true };
const NONE: ChartPoint = { key: null, label: "(none)", value: 2, other: false };

const BAR: WidgetMeta = {
  id: "0",
  kind: "chart",
  title: "Orders by status",
  identity: "orders",
  chart_kind: "bar",
  bucket: null,
  aggregate: "count",
  group_label: "Status",
  value_label: "Count",
};

const EN = translatorFor("en");

describe("numeric", () => {
  it("reads numbers and decimal strings; null and junk are gaps", () => {
    expect(numeric(3)).toBe(3);
    expect(numeric("12.50")).toBe(12.5);
    expect(numeric(null)).toBeNull();
    expect(numeric("abc")).toBeNull();
  });
});

describe("pointLabel", () => {
  it("labels the remainder Other and keeps the (none) group", () => {
    expect(pointLabel(OTHER, null)).toBe("Other");
    expect(pointLabel({ ...OTHER, label: "Something" }, null)).toBe("Other");
    expect(pointLabel(NONE, null)).toBe("(none)");
    expect(pointLabel(point("PAID", 1, "Paid"), null)).toBe("Paid");
  });

  it("formats date bucket keys", () => {
    expect(pointLabel(point("2026-06", 1), "month", EN)).toBe("Jun 2026");
  });
});

describe("valueRange", () => {
  it("keeps zero as the top of an all-negative series", () => {
    expect(valueRange([point("a", -5), point("b", -2)])).toEqual({ low: -5, high: 0 });
  });

  it("always includes zero and never collapses", () => {
    expect(valueRange([point("a", 5), point("b", 10)])).toEqual({ low: 0, high: 10 });
    expect(valueRange([point("a", -5), point("b", 10)])).toEqual({ low: -5, high: 10 });
    expect(valueRange([point("a", 0), point("b", null)])).toEqual({ low: 0, high: 1 });
  });
});

describe("barGeometry", () => {
  it("draws no bar for a null value and marks Other", () => {
    const bars = barGeometry([point("a", 10), point("b", null), OTHER]);
    expect(bars).toHaveLength(3);
    expect(bars[0]?.height).toBeGreaterThan(0);
    expect(bars[1]?.height).toBe(0);
    expect(bars[1]?.empty).toBe(true);
    expect(bars[2]?.other).toBe(true);
    // Taller value, taller bar; bars stand on the same baseline.
    const first = present(bars[0]);
    const other = present(bars[2]);
    expect(first.height).toBeGreaterThan(other.height);
    expect(first.y + first.height).toBeCloseTo(other.y + other.height);
    // Few bars are capped in width, centred in their band.
    expect(first.width).toBeLessThanOrEqual(72);
  });
});

describe("lineGeometry", () => {
  it("breaks the line at null values", () => {
    const line = lineGeometry([point("a", 1), point("b", 2), point("c", null), point("d", 3)]);
    // a-b is a line; d stands alone after the gap, so it is only a marker.
    expect(line.segments).toHaveLength(1);
    expect(line.segments[0]?.split(" ")).toHaveLength(2);
    expect(line.markers.map((m) => m.index)).toEqual([0, 1, 3]);
    const two = lineGeometry([point("a", 1), point("b", null), point("c", 2), point("d", 3)]);
    expect(two.segments).toHaveLength(1);
    expect(two.segments[0]?.split(" ")).toHaveLength(2);
  });
});

describe("chartSummary", () => {
  it("names the count, the highest and the lowest point", () => {
    const summary = chartSummary(
      BAR,
      {
        kind: "chart",
        points: [point("PAID", 12, "Paid"), point("NEW", 3, "New"), OTHER],
        truncated: false,
      },
      EN,
    );
    expect(summary).toBe(
      "Bar chart of Count by Status, 3 points. Highest: 12 at Paid. Lowest: 3 at New.",
    );
  });

  it("mentions values that are missing and dropped categories", () => {
    const summary = chartSummary(
      { ...BAR, aggregate: "avg", value_label: "Total" },
      {
        kind: "chart",
        points: [point("PAID", "10.50", "Paid"), point("NEW", null, "New")],
        truncated: true,
      },
      EN,
    );
    expect(summary).toBe(
      "Bar chart of Total by Status, 2 points. Every value is 10.50. " +
        "1 without a value. More categories are not shown.",
    );
  });

  it("describes a line chart with formatted buckets", () => {
    const summary = chartSummary(
      { ...BAR, chart_kind: "line", bucket: "month", group_label: "Created" },
      {
        kind: "chart",
        points: [point("2026-05", 1), point("2026-06", 4)],
        truncated: false,
      },
      EN,
    );
    expect(summary).toBe(
      "Line chart of Count by Created, 2 points. Highest: 4 at Jun 2026. Lowest: 1 at May 2026.",
    );
  });

  it("says when there are no values", () => {
    expect(chartSummary(BAR, { kind: "chart", points: [], truncated: false }, EN)).toBe(
      "Bar chart of Count by Status, no data.",
    );
  });
});
