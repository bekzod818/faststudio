import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { ApiError, type ApiClient } from "@/api/client";
import type { MetaResponse, Row, WidgetData, WidgetMeta } from "@/api/contract.gen";
import { formatNumber } from "@/features/dashboard/format";
import { testModel } from "@/test/fixtures";
import { fakeClient, renderRoutes } from "@/test/render";

import { DashboardPage } from "./DashboardPage";

const model = testModel();

function meta(dashboard?: WidgetMeta[]): MetaResponse {
  return {
    schema_version: "1",
    version: "0.0.0",
    title: "Admin",
    show_powered_by: true,
    max_action_keys: 100,
    max_export_rows: 10_000,
    user: { id: "1", username: "admin" },
    capabilities: { change_password: false, sign_out_everywhere: false },
    models: [model],
    ...(dashboard === undefined ? {} : { dashboard }),
  };
}

function widget(
  id: string,
  kind: WidgetMeta["kind"],
  title: string,
  extra: Partial<WidgetMeta> = {},
): WidgetMeta {
  return { id, kind, title, identity: "users", ...extra };
}

const CHART: Partial<WidgetMeta> = {
  chart_kind: "bar",
  bucket: null,
  aggregate: "count",
  group_label: "Status",
  value_label: "Count",
};

function row(id: number, email: string): Row {
  return {
    pk: String(id),
    data: { id, email, status: "DONE" },
    labels: {},
    many_labels: {},
    truncated: [],
  };
}

type Answer = WidgetData | Error | Promise<WidgetData>;

function setup(dashboard: WidgetMeta[] | undefined, answers: Record<string, Answer> = {}) {
  const get = vi.fn((url: string) => {
    if (url === "/meta") return Promise.resolve(meta(dashboard));
    const match = /^\/dashboard\/(.+)$/u.exec(url);
    const answer = match === null ? undefined : answers[decodeURIComponent(match[1] ?? "")];
    if (answer === undefined) return Promise.reject(new ApiError(404, "not_found", "Not found."));
    if (answer instanceof Error) return Promise.reject(answer);
    return Promise.resolve(answer);
  });
  const rendered = renderRoutes(
    [
      { path: "/", element: <DashboardPage /> },
      { path: "/models/:identity/items/:pk", element: <p>Record page</p> },
    ],
    { client: fakeClient({ get: get as unknown as ApiClient["get"] }) },
  );
  const widgetCalls = () =>
    get.mock.calls.map(([url]) => url).filter((url) => url.startsWith("/dashboard/"));
  return { ...rendered, get, widgetCalls };
}

/** The value, or a test failure when it is missing. */
function present<T>(value: T | null | undefined): T {
  if (value === null || value === undefined) throw new Error("expected a value");
  return value;
}

function region(name: string) {
  return screen.findByRole("region", { name });
}

describe("DashboardPage without widgets", () => {
  it.each([undefined, []])("shows only the models (dashboard %j)", async (dashboard) => {
    const { widgetCalls } = setup(dashboard);
    expect(await screen.findByRole("heading", { name: "Users" })).toBeVisible();
    expect(screen.queryByRole("region")).toBeNull();
    expect(widgetCalls()).toEqual([]);
  });
});

describe("DashboardPage widgets", () => {
  it("renders the widgets above the models, in order, one request each", async () => {
    const pending = new Promise<WidgetData>(() => undefined);
    const { widgetCalls } = setup(
      [
        widget("0", "metric", "Users"),
        widget("1", "metric", "Active users"),
        widget("2", "chart", "By status", CHART),
      ],
      { "0": pending, "1": pending, "2": pending },
    );
    const all = await screen.findAllByRole("region");
    const regions = all.slice(0, -1);
    expect(all.map((r) => within(r).getAllByRole("heading")[0]?.textContent)).toEqual([
      "Users",
      "Active users",
      "By status",
      "Models", // after the widgets, with the model cards as h3
    ]);
    expect(
      within(present(all.at(-1))).getByRole("heading", { level: 3, name: "Users" }),
    ).toBeVisible();
    // Loaded in parallel: every widget asked before any answered.
    await waitFor(() => {
      expect(widgetCalls()).toEqual(["/dashboard/0", "/dashboard/1", "/dashboard/2"]);
    });
    for (const r of regions) expect(within(r).getByRole("status")).toHaveTextContent("Loading");
    const models = screen.getByRole("link", { name: "Users" });
    // The widgets come first in document order.
    expect(
      present(regions[0]).compareDocumentPosition(models) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
  });

  it("shows an error in one widget without hiding the others", async () => {
    setup([widget("0", "metric", "Broken"), widget("1", "metric", "Fine")], {
      "0": new ApiError(500, "internal_error", "Boom"),
      "1": { kind: "metric", value: 7 },
    });
    const broken = await region("Broken");
    expect(await within(broken).findByRole("alert")).toHaveTextContent(
      "Could not load this widget.",
    );
    const fine = await region("Fine");
    expect(await within(fine).findByText("7")).toBeVisible();
  });

  it("formats metrics without losing precision", async () => {
    setup(
      [
        widget("0", "metric", "Count"),
        widget("1", "metric", "Revenue"),
        widget("2", "metric", "Average"),
        widget("3", "metric", "First order"),
      ],
      {
        "0": { kind: "metric", value: 1234 },
        "1": { kind: "metric", value: "12345678901234567890.12" },
        "2": { kind: "metric", value: null },
        "3": { kind: "metric", value: "2026-01-02" },
      },
    );
    expect(await within(await region("Count")).findByText(formatNumber(1234, "en"))).toBeVisible();
    expect(
      await within(await region("Revenue")).findByText(
        formatNumber("12345678901234567890.12", "en"),
      ),
    ).toBeVisible();
    expect(formatNumber("12345678901234567890.12", "en").replace(/\D/gu, "")).toBe(
      "1234567890123456789012",
    );
    expect(await within(await region("Average")).findByText("No value")).toBeInTheDocument();
    const date = await within(await region("First order")).findByText(/2026/u);
    expect(date.closest("time")).toHaveAttribute("datetime", "2026-01-02");
  });

  it("lists recent records with the model's cells, each linking to its record", async () => {
    const user = userEvent.setup();
    const { router } = setup(
      [widget("0", "records", "New users", { fields: ["email", "status"] })],
      { "0": { kind: "records", rows: [row(1, "ann@example.com"), row(2, "bob@example.com")] } },
    );
    const box = await region("New users");
    const table = await within(box).findByRole("table", { name: "New users" });
    expect(
      within(table)
        .getAllByRole("columnheader")
        .map((th) => th.textContent),
    ).toEqual(["Email", "Status"]);
    expect(within(table).getAllByText("Done")).toHaveLength(2);
    const link = within(table).getByRole("link", { name: "ann@example.com" });
    expect(link).toHaveAttribute("href", "/models/users/items/1");
    await user.click(link);
    expect(await screen.findByText("Record page")).toBeVisible();
    expect(router.state.location.pathname).toBe("/models/users/items/1");
  });

  it("encodes record keys in links", async () => {
    setup([widget("0", "records", "New users", { fields: ["email"] })], {
      "0": { kind: "records", rows: [{ ...row(1, "ann@example.com"), pk: "a/b%2F" }] },
    });
    const table = await within(await region("New users")).findByRole("table");
    expect(within(table).getByRole("link", { name: "ann@example.com" })).toHaveAttribute(
      "href",
      "/models/users/items/a%2Fb%252F",
    );
  });

  it("renders markup from titles, labels and cells as text", async () => {
    const markup = '<img src=x onerror="alert(1)">';
    const { container } = setup(
      [
        widget("0", "chart", markup, CHART),
        widget("1", "records", "New users", { fields: ["email"] }),
      ],
      {
        "0": {
          kind: "chart",
          points: [
            { key: "x", label: markup, value: 2, other: false },
            { key: "y", label: "Plain", value: 1, other: false },
          ],
          truncated: false,
        },
        "1": { kind: "records", rows: [row(1, markup)] },
      },
    );
    expect(await screen.findByRole("heading", { name: markup })).toBeVisible();
    expect(await screen.findByRole("link", { name: markup })).toBeVisible();
    await waitFor(() => {
      expect(
        screen.getByRole("img", {
          name: (accessibleName) => accessibleName.includes(`Highest: 2 at ${markup}.`),
        }),
      ).toBeInTheDocument();
    });
    expect(container.querySelector("img")).toBeNull();
  });

  it("says when there are no recent records", async () => {
    setup([widget("0", "records", "New users", { fields: ["email"] })], {
      "0": { kind: "records", rows: [] },
    });
    expect(await within(await region("New users")).findByText("No records yet.")).toBeVisible();
  });

  it("says when a chart has no data", async () => {
    setup([widget("0", "chart", "By status", CHART)], {
      "0": { kind: "chart", points: [], truncated: false },
    });
    const box = await region("By status");
    expect(await within(box).findByText("No data yet.")).toBeVisible();
    expect(within(box).queryByRole("img")).toBeNull();
  });
});
