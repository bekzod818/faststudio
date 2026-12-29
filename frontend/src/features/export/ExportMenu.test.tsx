import { screen, within } from "@testing-library/react";

import { ApiError, type ApiClient } from "@/api/client";
import type { ListResponse, MetaResponse, ModelMeta } from "@/api/contract.gen";
import { DEV_CONFIG } from "@/lib/config";
import { ModelListRoute } from "@/features/list/ListPage";
import { testModel } from "@/test/fixtures";
import { fakeClient, renderRoutes } from "@/test/render";

import { exportUrl } from "./export";

function meta(model: ModelMeta, maxExportRows = 100): MetaResponse {
  return {
    schema_version: "1",
    version: "0.0.0",
    title: "Admin",
    show_powered_by: true,
    max_action_keys: 100,
    max_export_rows: maxExportRows,
    user: { id: "1", username: "admin" },
    capabilities: { change_password: false, sign_out_everywhere: false },
    models: [model],
  };
}

interface Options {
  formats?: ModelMeta["export_formats"];
  total?: number;
  maxExportRows?: number;
}

function setup(
  path: string,
  { formats = ["csv", "xlsx"], total = 5, maxExportRows = 100 }: Options = {},
) {
  const model = testModel({ export_formats: formats });
  const list: ListResponse = { items: [], total, page: 1, page_size: model.page_size };
  const get = vi.fn((url: string) => {
    if (url === "/meta") return Promise.resolve(meta(model, maxExportRows));
    if (url === "/models/users/items") return Promise.resolve(list);
    return Promise.reject(new ApiError(404, "not_found", "Not found."));
  });
  return renderRoutes([{ path: "/models/:identity", element: <ModelListRoute /> }], {
    client: fakeClient({ get: get as unknown as ApiClient["get"] }),
    path,
    config: DEV_CONFIG,
  });
}

describe("exportUrl", () => {
  it("carries the view's search, filters and ordering, never the page", () => {
    const url = exportUrl(
      "/admin/api/v1",
      "users",
      {
        page: 3,
        q: "ann & co",
        ordering: ["-email", "id"],
        filters: { is_active: "true" },
        ranges: {},
      },
      "xlsx",
    );
    const [path, search] = url.split("?");
    expect(path).toBe("/admin/api/v1/models/users/export");
    expect(Object.fromEntries(new URLSearchParams(search))).toEqual({
      format: "xlsx",
      q: "ann & co",
      ordering: "-email,id",
      "filter[is_active]": "true",
    });
  });

  it("escapes the identity", () => {
    const url = exportUrl(
      "/a",
      "a/b",
      { page: 1, q: "", ordering: [], filters: {}, ranges: {} },
      "csv",
    );
    expect(url).toBe("/a/models/a%2Fb/export?format=csv");
  });
});

describe("ExportMenu", () => {
  it("offers a download link per format for the current view", async () => {
    setup("/models/users?q=ann&filter[is_active]=true&page=1");
    const group = await screen.findByRole("group", { name: "Export users" });
    const csv = await within(group).findByRole("link", { name: "Export CSV" });
    const xlsx = within(group).getByRole("link", { name: "Export Excel" });
    expect(csv).toHaveAttribute("download");
    expect(csv.getAttribute("href")).toBe(
      "/admin/api/v1/models/users/export?format=csv&q=ann&filter%5Bis_active%5D=true",
    );
    expect(xlsx.getAttribute("href")).toContain("format=xlsx");
  });

  it("offers only the formats /meta lists", async () => {
    setup("/models/users", { formats: ["csv"] });
    const group = await screen.findByRole("group", { name: "Export users" });
    expect(await within(group).findByRole("link", { name: "Export CSV" })).toBeVisible();
    expect(within(group).queryByRole("link", { name: "Export Excel" })).toBeNull();
  });

  it("is absent when export is not allowed", async () => {
    setup("/models/users", { formats: [] });
    expect(await screen.findByRole("heading", { level: 1, name: "Users" })).toBeVisible();
    expect(screen.queryByRole("group", { name: "Export users" })).toBeNull();
    expect(screen.queryByRole("button", { name: /Export/ })).toBeNull();
  });

  it("explains the row cap instead of downloading", async () => {
    setup("/models/users", { total: 101, maxExportRows: 100 });
    const note = await screen.findByText(/At most 100 records can be exported/);
    const button = screen.getByRole("button", { name: "Export CSV" });
    expect(button).toHaveAttribute("aria-disabled", "true");
    expect(button).toHaveAccessibleDescription(note.textContent);
    button.focus();
    expect(button).toHaveFocus(); // reachable by keyboard, unlike a disabled button
    expect(screen.queryByRole("link", { name: /Export/ })).toBeNull();
  });

  it("allows exactly the cap", async () => {
    setup("/models/users", { total: 100, maxExportRows: 100 });
    expect(await screen.findByRole("link", { name: "Export CSV" })).toBeVisible();
  });

  it("has nothing to export from an empty list", async () => {
    setup("/models/users", { total: 0 });
    expect(await screen.findByText("Nothing to export.")).toBeVisible();
    const button = screen.getByRole("button", { name: "Export Excel" });
    expect(button).toHaveAttribute("aria-disabled", "true");
    expect(button).toHaveAccessibleDescription("Nothing to export.");
  });
});
