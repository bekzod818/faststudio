import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { ApiError, type ApiClient, type GetOptions } from "@/api/client";
import type { ChoicesResponse, ListResponse, MetaResponse, ModelMeta } from "@/api/contract.gen";
import { DEV_CONFIG } from "@/lib/config";
import { testField, testModel } from "@/test/fixtures";
import { fakeClient, renderRoutes } from "@/test/render";

import { ModelListRoute } from "./ListPage";

// vitest runs in Asia/Tashkent (UTC+5, no DST): aware datetimes carry +05:00.
const model: ModelMeta = testModel({
  export_formats: ["csv"],
  list_filter: [
    { field: "is_active", kind: "boolean", choices: [] },
    { field: "team_id", kind: "relation", choices: [] },
    { field: "owner_id", kind: "relation", choices: [] },
    { field: "due", kind: "date_range", choices: [] },
    { field: "created_at", kind: "datetime_range", choices: [] },
    { field: "stamped", kind: "datetime_range", choices: [] },
    { field: "qty", kind: "number_range", choices: [] },
  ],
  fields: [
    ...testModel().fields,
    testField({
      name: "owner_id",
      label: "Owner",
      type: "foreign_key",
      relation: { target_identity: null, target_field: null, value_type: "integer" },
    }),
    testField({ name: "due", label: "Due", type: "date", nullable: true }),
    testField({ name: "created_at", label: "Created at", type: "datetime", timezone: true }),
    testField({ name: "stamped", label: "Stamped", type: "datetime", timezone: false }),
    testField({ name: "qty", label: "Quantity", type: "integer", min_value: 0, max_value: 100 }),
  ],
});

const META: MetaResponse = {
  schema_version: "1",
  version: "0.0.0",
  title: "Admin",
  show_powered_by: true,
  max_action_keys: 100,
  max_export_rows: 10_000,
  user: { id: "1", username: "admin" },
  capabilities: { change_password: false, sign_out_everywhere: false },
  models: [model],
};

const TEAMS = [
  { value: "1", label: "Core" },
  { value: "2", label: "Docs" },
];

const EMPTY: ListResponse = { items: [], total: 3, page: 1, page_size: 2 };
const routes = [{ path: "/models/:identity", element: <ModelListRoute /> }];

function setup(
  path: string,
  {
    list = () => Promise.resolve(EMPTY),
    label = (value: string) =>
      value === "7"
        ? Promise.resolve<ChoicesResponse>({ items: [{ value: "7", label: "Seven" }], total: 1 })
        : Promise.reject(new ApiError(404, "not_found", "Not found.")),
  }: {
    list?: (options: GetOptions | undefined) => Promise<ListResponse>;
    label?: (value: string) => Promise<ChoicesResponse>;
  } = {},
) {
  const get = vi.fn((url: string, options?: GetOptions) => {
    if (url === "/meta") return Promise.resolve(META);
    if (url === "/models/users/items") return list(options);
    if (url === "/models/users/fields/team_id/choices") {
      const value = options?.params?.value;
      if (value !== undefined) return label(String(value));
      return Promise.resolve<ChoicesResponse>({ items: TEAMS, total: 2 });
    }
    return Promise.reject(new ApiError(404, "not_found", "Not found."));
  });
  const rendered = renderRoutes(routes, {
    client: fakeClient({ get: get as unknown as ApiClient["get"] }),
    path,
    config: { ...DEV_CONFIG, apiUrl: "/admin/api/v1" },
  });
  const listCalls = () =>
    get.mock.calls.filter(([url]) => url === "/models/users/items").map(([, o]) => o?.params);
  const labelCalls = () =>
    get.mock.calls
      .filter(([url, o]) => url.endsWith("/choices") && o?.params?.value !== undefined)
      .map(([, o]) => o?.params?.value);
  return { ...rendered, get, listCalls, labelCalls };
}

function range(name: string) {
  return screen.getByRole("group", { name });
}

describe("relation filters", () => {
  it("picks a record from the target's choices and puts its key in the URL", async () => {
    const { router, listCalls, labelCalls } = setup("/models/users");
    const box = await screen.findByRole("combobox", { name: "Team" });
    expect(box).toHaveAttribute("placeholder", "All");
    await userEvent.click(box);
    await userEvent.click(await screen.findByRole("option", { name: "Docs" }));
    await waitFor(() => {
      expect(router.state.location.search).toBe("?filter%5Bteam_id%5D=2");
    });
    await waitFor(() => {
      expect(listCalls().at(-1)).toEqual({ page: 1, "filter[team_id]": "2" });
    });
    expect(box).toHaveValue("Docs");
    expect(labelCalls()).toEqual([]); // the chosen label is known: no lookup
  });

  it("offers Empty for a nullable relation", async () => {
    const { router } = setup("/models/users");
    await userEvent.click(await screen.findByRole("combobox", { name: "Team" }));
    await userEvent.click(await screen.findByRole("option", { name: "Empty" }));
    await waitFor(() => {
      expect(router.state.location.search).toBe("?filter%5Bteam_id%5D=null");
    });
    expect(screen.getByRole("combobox", { name: "Team" })).toHaveValue("Empty");
  });

  it("labels a key restored from the URL with one lookup", async () => {
    const { labelCalls, listCalls } = setup("/models/users?filter[team_id]=7");
    const box = await screen.findByRole("combobox", { name: "Team" });
    await waitFor(() => {
      expect(box).toHaveValue("Seven");
    });
    expect(labelCalls()).toEqual(["7"]);
    expect(listCalls()[0]).toEqual({ page: 1, "filter[team_id]": "7" });
  });

  it("labels a key the server writes another way (007 is 7)", async () => {
    const { labelCalls } = setup("/models/users?filter[team_id]=007", {
      label: () =>
        Promise.resolve<ChoicesResponse>({ items: [{ value: "7", label: "Seven" }], total: 1 }),
    });
    const box = await screen.findByRole("combobox", { name: "Team" });
    await waitFor(() => {
      expect(box).toHaveValue("Seven");
    });
    expect(labelCalls()).toEqual(["007"]);
  });

  it("shows the key itself when the lookup is refused (404), and still filters", async () => {
    const { listCalls } = setup("/models/users?filter[team_id]=8");
    const box = await screen.findByRole("combobox", { name: "Team" });
    await waitFor(() => {
      expect(listCalls()).toHaveLength(1);
    });
    expect(box).toHaveValue("8");
    expect(listCalls()[0]).toEqual({ page: 1, "filter[team_id]": "8" });
  });

  it("clears the relation filter", async () => {
    const { router } = setup("/models/users?filter[team_id]=7");
    await userEvent.click(await screen.findByRole("button", { name: "Clear Team" }));
    await waitFor(() => {
      expect(router.state.location.search).toBe("");
    });
    expect(screen.getByRole("combobox", { name: "Team" })).toHaveValue("");
    expect(screen.getByRole("combobox", { name: "Team" })).toHaveFocus();
  });

  it("renders no control for a relation without a target to pick from", async () => {
    const { listCalls } = setup("/models/users?filter[owner_id]=3");
    await screen.findByRole("combobox", { name: "Team" });
    expect(screen.queryByLabelText("Owner")).toBeNull();
    expect(screen.queryByRole("group", { name: "Owner" })).toBeNull();
    expect(listCalls()[0]).toEqual({ page: 1 });
  });
});

describe("range filters", () => {
  it("uses a labelled fieldset per range, with From and To", async () => {
    setup("/models/users");
    const due = await screen.findByRole("group", { name: "Due" });
    expect(due.tagName).toBe("FIELDSET");
    expect(within(due).getByLabelText("From")).toHaveAttribute("type", "date");
    expect(within(due).getByLabelText("To")).toHaveAttribute("type", "date");
    expect(within(range("Created at")).getByLabelText("From")).toHaveAttribute(
      "type",
      "datetime-local",
    );
    const qty = within(range("Quantity")).getByLabelText("From");
    expect(qty).toHaveAttribute("type", "text");
    expect(qty).toHaveAttribute("inputmode", "numeric");
    expect(within(due).getByRole("button", { name: "Apply Due" })).toHaveTextContent("Apply");
  });

  it("applies a date range on Apply", async () => {
    const { router, listCalls } = setup("/models/users?q=ann");
    const due = await screen.findByRole("group", { name: "Due" });
    await userEvent.type(within(due).getByLabelText("From"), "2026-01-01");
    await userEvent.type(within(due).getByLabelText("To"), "2026-01-31");
    expect(listCalls()).toHaveLength(1); // nothing is sent while typing
    await userEvent.click(within(due).getByRole("button", { name: "Apply Due" }));
    await waitFor(() => {
      expect(router.state.location.search).toBe(
        "?q=ann&filter%5Bdue%5D%5Bgte%5D=2026-01-01&filter%5Bdue%5D%5Blte%5D=2026-01-31",
      );
    });
    await waitFor(() => {
      expect(listCalls().at(-1)).toEqual({
        page: 1,
        q: "ann",
        "filter[due][gte]": "2026-01-01",
        "filter[due][lte]": "2026-01-31",
      });
    });
  });

  it("sends aware datetimes with the browser's offset and the end of the 'to' minute", async () => {
    const { router, listCalls } = setup("/models/users");
    const created = await screen.findByRole("group", { name: "Created at" });
    await userEvent.type(within(created).getByLabelText("From"), "2026-01-06T09:00");
    await userEvent.type(within(created).getByLabelText("To"), "2026-01-06T18:30");
    await userEvent.keyboard("{Enter}"); // Enter in a field applies, like the button
    await waitFor(() => {
      expect(listCalls().at(-1)).toEqual({
        page: 1,
        "filter[created_at][gte]": "2026-01-06T09:00+05:00",
        "filter[created_at][lte]": "2026-01-06T18:30:59.999999+05:00",
      });
    });
    // The offset's `+` is encoded in the URL, so it never reads as a space.
    expect(router.state.location.search).toContain("2026-01-06T09%3A00%2B05%3A00");
  });

  it("sends naive datetimes as typed, without an offset", async () => {
    const { listCalls } = setup("/models/users");
    const stamped = await screen.findByRole("group", { name: "Stamped" });
    await userEvent.type(within(stamped).getByLabelText("To"), "2026-01-06T18:30");
    await userEvent.click(within(stamped).getByRole("button", { name: "Apply Stamped" }));
    await waitFor(() => {
      expect(listCalls().at(-1)).toEqual({
        page: 1,
        "filter[stamped][lte]": "2026-01-06T18:30:59.999999",
      });
    });
  });

  it("refuses a from after its to, and says why next to the fields", async () => {
    const { router } = setup("/models/users");
    const qty = await screen.findByRole("group", { name: "Quantity" });
    const from = within(qty).getByLabelText("From");
    const to = within(qty).getByLabelText("To");
    await userEvent.type(from, "50");
    await userEvent.type(to, "5");
    await userEvent.click(within(qty).getByRole("button", { name: "Apply Quantity" }));
    const alert = await within(qty).findByRole("alert");
    expect(alert).toHaveTextContent("“From” must not be after “To”.");
    expect(from).toHaveAttribute("aria-invalid", "true");
    expect(to).toHaveAttribute("aria-invalid", "true");
    expect(from).toHaveAccessibleDescription("“From” must not be after “To”.");
    expect(from).toHaveFocus();
    expect(router.state.location.search).toBe("");
    // Fixing it clears the message.
    await userEvent.clear(to);
    await userEvent.type(to, "60{Enter}");
    await waitFor(() => {
      expect(router.state.location.search).toBe(
        "?filter%5Bqty%5D%5Bgte%5D=50&filter%5Bqty%5D%5Blte%5D=60",
      );
    });
    expect(within(qty).queryByRole("alert")).toBeNull();
    expect(from).toHaveAttribute("aria-invalid", "false");
  });

  it("explains a number the column cannot take", async () => {
    const { router } = setup("/models/users");
    const qty = await screen.findByRole("group", { name: "Quantity" });
    const to = within(qty).getByLabelText("To");
    await userEvent.type(to, "2.5{Enter}");
    expect(await within(qty).findByRole("alert")).toHaveTextContent("Enter a whole number.");
    expect(to).toHaveAttribute("aria-invalid", "true");
    expect(within(qty).getByLabelText("From")).toHaveAttribute("aria-invalid", "false");
    expect(to).toHaveFocus();
    await userEvent.clear(to);
    await userEvent.type(to, "1e3{Enter}");
    expect(await within(qty).findByRole("alert")).toHaveTextContent("Enter a number.");
    await userEvent.clear(to);
    await userEvent.type(to, "500{Enter}");
    expect(await within(qty).findByRole("alert")).toHaveTextContent("Use a value of at most 100.");
    expect(router.state.location.search).toBe("");
  });

  it("restores the inputs from the URL, and follows back and forward", async () => {
    const { router } = setup(
      "/models/users?filter[created_at][gte]=2026-01-06T04:00Z&filter[qty][lte]=9",
    );
    const created = await screen.findByRole("group", { name: "Created at" });
    // 04:00Z is 09:00 in Tashkent.
    expect(within(created).getByLabelText("From")).toHaveValue("2026-01-06T09:00");
    const qty = range("Quantity");
    expect(within(qty).getByLabelText("To")).toHaveValue("9");
    await userEvent.clear(within(qty).getByLabelText("To"));
    await userEvent.type(within(qty).getByLabelText("To"), "12{Enter}");
    await waitFor(() => {
      expect(router.state.location.search).toContain("filter%5Bqty%5D%5Blte%5D=12");
    });
    await act(() => router.navigate(-1));
    await waitFor(() => {
      expect(within(range("Quantity")).getByLabelText("To")).toHaveValue("9");
    });
    await act(() => router.navigate(1));
    await waitFor(() => {
      expect(within(range("Quantity")).getByLabelText("To")).toHaveValue("12");
    });
  });

  it("drops a range from an edited link whose from is after its to", async () => {
    const { listCalls } = setup("/models/users?filter[qty][gte]=9&filter[qty][lte]=1");
    await screen.findByRole("group", { name: "Quantity" });
    expect(listCalls()[0]).toEqual({ page: 1 });
  });

  it("clears one range, keeping focus in its fieldset", async () => {
    const { router } = setup("/models/users?filter[qty][gte]=1&filter[due][gte]=2026-01-01");
    const qty = await screen.findByRole("group", { name: "Quantity" });
    await userEvent.click(within(qty).getByRole("button", { name: "Clear Quantity" }));
    await waitFor(() => {
      expect(router.state.location.search).toBe("?filter%5Bdue%5D%5Bgte%5D=2026-01-01");
    });
    expect(within(qty).getByLabelText("From")).toHaveValue("");
    expect(within(qty).getByLabelText("From")).toHaveFocus();
    expect(within(qty).queryByRole("button", { name: "Clear Quantity" })).toBeNull();
  });
});

describe("all filters", () => {
  it("clears every filter at once, keeping the search and ordering", async () => {
    const { router } = setup(
      "/models/users?q=ann&ordering=email&filter[is_active]=true&filter[team_id]=7&filter[qty][gte]=1",
    );
    const clear = await screen.findByRole("button", { name: "Clear filters" });
    await userEvent.click(clear);
    await waitFor(() => {
      expect(router.state.location.search).toBe("?q=ann&ordering=email");
    });
    expect(screen.queryByRole("button", { name: "Clear filters" })).toBeNull();
    expect(screen.getByRole("group", { name: "Filters" })).toHaveFocus();
    expect(screen.getByRole("combobox", { name: "Team" })).toHaveValue("");
    expect(screen.getByLabelText("Is active")).toHaveValue("");
  });

  it("has no clear button while nothing is filtered", async () => {
    setup("/models/users?q=ann");
    await screen.findByRole("group", { name: "Filters" });
    expect(screen.queryByRole("button", { name: "Clear filters" })).toBeNull();
  });

  it("exports with the same filters as the list", async () => {
    setup(
      "/models/users?filter[team_id]=7&filter[created_at][gte]=2026-01-06T09:00%2B05:00&filter[qty][lte]=9",
      { list: () => Promise.resolve({ ...EMPTY, total: 3, items: [] }) },
    );
    const link = await screen.findByRole("link", { name: "Export CSV" });
    const href = new URL(link.getAttribute("href") ?? "", "http://localhost");
    expect(href.pathname).toBe("/admin/api/v1/models/users/export");
    expect([...href.searchParams]).toEqual([
      ["format", "csv"],
      ["filter[team_id]", "7"],
      ["filter[created_at][gte]", "2026-01-06T09:00+05:00"],
      ["filter[qty][lte]", "9"],
    ]);
    expect(link.getAttribute("href")).toContain("2026-01-06T09%3A00%2B05%3A00");
  });

  it("shows the server's message when it refuses a filter", async () => {
    setup("/models/users?filter[qty][gte]=1", {
      list: () =>
        Promise.reject(
          new ApiError(400, "invalid_query", "The value of a number filter is not valid."),
        ),
    });
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Could not load users.");
    expect(alert).toHaveTextContent("The value of a number filter is not valid.");
    expect(within(alert).getByRole("button", { name: "Reset view" })).toBeVisible();
  });
});
