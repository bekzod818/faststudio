import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import type { ChartData, WidgetMeta } from "@/api/contract.gen";

import { ChartWidget } from "./ChartWidget";
import { formatNumber } from "./format";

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

const LINE: WidgetMeta = {
  ...BAR,
  title: "Orders per day",
  chart_kind: "line",
  bucket: "day",
  group_label: "Created",
};

const CATEGORIES: ChartData = {
  kind: "chart",
  truncated: false,
  points: [
    { key: "PAID", label: "Paid", value: 12, other: false },
    { key: null, label: "(none)", value: 5, other: false },
    { key: "NEW", label: "New", value: null, other: false },
    { key: null, label: "Other", value: 3, other: true },
  ],
};

const DAYS: ChartData = {
  kind: "chart",
  truncated: false,
  points: [
    { key: "2026-06-13", label: "2026-06-13", value: 1, other: false },
    { key: "2026-06-14", label: "2026-06-14", value: 2, other: false },
    { key: "2026-06-15", label: "2026-06-15", value: null, other: false },
    { key: "2026-06-16", label: "2026-06-16", value: 4, other: false },
  ],
};

/** The value, or a test failure when it is missing. */
function present<T>(value: T | null | undefined): T {
  if (value === null || value === undefined) throw new Error("expected a value");
  return value;
}

function renderChart(widget: WidgetMeta, data: ChartData) {
  return render(<ChartWidget widget={widget} data={data} />);
}

describe("ChartWidget", () => {
  it("is an image with a summary of the data", () => {
    renderChart(BAR, CATEGORIES);
    const img = screen.getByRole("img");
    expect(img.tagName.toLowerCase()).toBe("svg");
    expect(img).toHaveAccessibleName(
      "Bar chart of Count by Status, 4 points. Highest: 12 at Paid. Lowest: 3 at Other. 1 without a value.",
    );
  });

  it("draws axis labels, a bar per value and Other distinctly", () => {
    const { container } = renderChart(BAR, CATEGORIES);
    const svg = present(container.querySelector("svg"));
    expect(within(svg as unknown as HTMLElement).getByText("Status")).toBeInTheDocument();
    expect(within(svg as unknown as HTMLElement).getByText("Count")).toBeInTheDocument();
    const bars = svg.querySelectorAll("[data-bar]");
    expect(bars).toHaveLength(3); // the null value has no bar
    const other = present(svg.querySelector('[data-bar][data-other="true"]'));
    const plain = present(svg.querySelector('[data-bar][data-other="false"]'));
    expect(other.getAttribute("class")).not.toBe(plain.getAttribute("class"));
    // A solid token with 3:1 against the card (#160; contrast.test.ts checks it).
    expect(other.getAttribute("class")).toBe("fill-chart-other");
    expect(within(svg as unknown as HTMLElement).getByText("Other")).toBeInTheDocument();
    expect(within(svg as unknown as HTMLElement).getByText("(none)")).toBeInTheDocument();
  });

  it("draws an all-negative series with distinct ticks and no React warnings", () => {
    const errors = vi.spyOn(console, "error").mockImplementation(() => undefined);
    try {
      const { container } = renderChart(
        { ...BAR, aggregate: "sum", value_label: "Balance" },
        {
          kind: "chart",
          truncated: false,
          points: [
            { key: "A", label: "A", value: -5, other: false },
            { key: "B", label: "B", value: -2, other: false },
          ],
        },
      );
      const ticks = [...container.querySelectorAll("[data-tick]")].map((t) => t.textContent);
      expect(ticks.length).toBeGreaterThan(0);
      expect(new Set(ticks).size).toBe(ticks.length);
      expect(errors).not.toHaveBeenCalled();
    } finally {
      errors.mockRestore();
    }
  });

  it("never uses style attributes (strict CSP)", () => {
    const { container } = renderChart(BAR, CATEGORIES);
    expect(container.querySelectorAll("[style]")).toHaveLength(0);
    const line = renderChart(LINE, DAYS);
    expect(line.container.querySelectorAll("[style]")).toHaveLength(0);
  });

  it("shows the same data as a table with the toggle", async () => {
    const user = userEvent.setup();
    renderChart(BAR, CATEGORIES);
    const toggle = screen.getByRole("button", { name: "Show as table: Orders by status" });
    expect(toggle).toHaveAttribute("aria-pressed", "false");
    expect(screen.queryByRole("table")).toBeNull();
    await user.click(toggle);
    expect(toggle).toHaveAttribute("aria-pressed", "true");
    const table = screen.getByRole("table", { name: "Orders by status" });
    expect(screen.queryByRole("img")).toBeNull();
    expect(
      within(table)
        .getAllByRole("columnheader")
        .map((th) => th.textContent),
    ).toEqual(["Status", "Count"]);
    const rows = within(table)
      .getAllByRole("row")
      .slice(1)
      .map((tr) =>
        within(tr)
          .getAllByRole("cell")
          .map((td) => td.textContent),
      );
    expect(rows).toEqual([
      ["Paid", "12"],
      ["(none)", "5"],
      ["New", "—No value"],
      ["Other", "3"],
    ]);
    await user.click(toggle);
    expect(screen.queryByRole("table")).toBeNull();
    expect(screen.getByRole("img")).toBeVisible();
  });

  it("names each toggle after its chart, starting with the visible text (#159)", () => {
    render(
      <>
        <ChartWidget widget={BAR} data={CATEGORIES} />
        <ChartWidget widget={LINE} data={DAYS} />
      </>,
    );
    const toggles = screen.getAllByRole("button");
    // WCAG 2.5.3: the name contains the visible label, so speech input finds it.
    expect(toggles.map((toggle) => toggle.textContent)).toEqual(["Show as table", "Show as table"]);
    expect(toggles.map((toggle) => toggle.getAttribute("aria-label"))).toEqual([
      "Show as table: Orders by status",
      "Show as table: Orders per day",
    ]);
  });

  it("toggles from the keyboard", async () => {
    const user = userEvent.setup();
    renderChart(BAR, CATEGORIES);
    await user.tab();
    const toggle = screen.getByRole("button", { name: "Show as table: Orders by status" });
    expect(toggle).toHaveFocus();
    await user.keyboard("{Enter}");
    expect(screen.getByRole("table")).toBeVisible();
    await user.keyboard(" ");
    expect(screen.queryByRole("table")).toBeNull();
    expect(toggle).toHaveFocus();
  });

  it("notes truncated categories", () => {
    renderChart({ ...BAR, aggregate: "avg" }, { ...CATEGORIES, truncated: true });
    expect(screen.getByText("Only the top categories are shown.")).toBeVisible();
    expect(screen.getByRole("img")).toHaveAccessibleName(/More categories are not shown\.$/u);
  });

  it("keeps decimal strings exact in the table", async () => {
    const user = userEvent.setup();
    renderChart(
      { ...BAR, aggregate: "sum", value_label: "Total" },
      {
        kind: "chart",
        truncated: false,
        points: [{ key: "PAID", label: "Paid", value: "12345678901234567.89", other: false }],
      },
    );
    await user.click(screen.getByRole("button", { name: "Show as table: Orders by status" }));
    expect(
      screen.getByRole("cell", { name: formatNumber("12345678901234567.89", "en") }),
    ).toBeVisible();
  });

  it("draws a line with gaps for null values and formats date buckets", async () => {
    const user = userEvent.setup();
    const { container } = renderChart(LINE, DAYS);
    const svg = present(container.querySelector("svg"));
    expect(svg.querySelectorAll("polyline")).toHaveLength(1); // 13-14; 16 stands alone
    expect(svg.querySelectorAll("[data-marker]")).toHaveLength(3);
    expect(screen.getByRole("img")).toHaveAccessibleName(
      /^Line chart of Count by Created, 4 points/u,
    );
    await user.click(screen.getByRole("button", { name: "Show as table: Orders per day" }));
    const table = screen.getByRole("table", { name: "Orders per day" });
    const firstCell = present(within(table).getAllByRole("cell")[0]);
    expect(firstCell.textContent).toBe(
      new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeZone: "UTC" }).format(
        new Date(Date.UTC(2026, 5, 13)),
      ),
    );
  });
});
