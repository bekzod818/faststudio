import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { ApiError, type ApiClient, type GetOptions } from "@/api/client";
import type { ListResponse, MetaResponse, ModelMeta, Row } from "@/api/contract.gen";
import { CreateRoute, RecordRoute } from "@/features/record/RecordPages";
import { toast } from "@/lib/toast";
import { testField, testModel } from "@/test/fixtures";
import { fakeClient, renderRoutes } from "@/test/render";

import { createChildPath, parentLink, PANEL_PAGE_SIZE } from "./related";

const PANEL = { name: "members", label: "Users", target_identity: "users", fk_field: "team_id" };

function teams(overrides: Partial<ModelMeta> = {}): ModelMeta {
  return testModel({
    identity: "teams",
    name: "Team",
    name_plural: "Teams",
    list_display: ["id", "name"],
    search_fields: ["name"],
    list_filter: [],
    sortable_fields: ["id"],
    related: [PANEL],
    fields: [
      testField({ name: "id", label: "ID", type: "integer", primary_key: true, readonly: true }),
      testField({ name: "name", label: "Name" }),
    ],
    ...overrides,
  });
}

const TEAM: Row = {
  pk: "3",
  data: { id: 3, name: "Core" },
  labels: {},
  many_labels: {},
  truncated: [],
};

function member(id: number, email: string): Row {
  return {
    pk: String(id),
    data: { id, email, is_active: true, status: "TODO", team_id: 3 },
    labels: { team_id: "Core" },
    many_labels: {},
    truncated: [],
  };
}

const routes = [
  { path: "/models/:identity", element: <p>List</p> },
  { path: "/models/:identity/new", element: <CreateRoute /> },
  { path: "/models/:identity/items/:pk", element: <RecordRoute /> },
];

function setup(
  path: string,
  options: {
    parent?: ModelMeta;
    child?: ModelMeta | null;
    members?: (params: GetOptions["params"]) => Promise<ListResponse>;
    team?: () => Promise<Row>;
    client?: Partial<ApiClient>;
    others?: ModelMeta[];
    responses?: Record<string, (params: GetOptions["params"]) => Promise<unknown>>;
  } = {},
) {
  const child = options.child === undefined ? testModel() : options.child;
  const meta: MetaResponse = {
    schema_version: "1",
    version: "0",
    title: "Admin",
    show_powered_by: true,
    max_action_keys: 100,
    max_export_rows: 10_000,
    user: { id: "1", username: "admin" },
    capabilities: { change_password: false, sign_out_everywhere: false },
    models: [
      options.parent ?? teams(),
      ...(child === null ? [] : [child]),
      ...(options.others ?? []),
    ],
  };
  const members =
    options.members ??
    (() =>
      Promise.resolve({
        items: [member(7, "ann@example.com"), member(8, "bob@example.com")],
        total: 2,
        page: 1,
        page_size: PANEL_PAGE_SIZE,
      }));
  const get = vi.fn((url: string, getOptions?: GetOptions) => {
    if (url === "/meta") return Promise.resolve(meta);
    const response = options.responses?.[url];
    if (response !== undefined) return response(getOptions?.params);
    if (url === "/models/teams/items/3") return options.team?.() ?? Promise.resolve(TEAM);
    if (url === "/models/users/items") return members(getOptions?.params);
    return Promise.reject(new ApiError(404, "not_found", "Not found."));
  });
  const client = fakeClient({ get: get as unknown as ApiClient["get"], ...options.client });
  return { ...renderRoutes(routes, { client, path }), get };
}

afterEach(() => {
  toast.clear();
});

describe("related helpers", () => {
  const child = testModel();
  const models = [teams(), child];

  it("builds the child create path for one parent", () => {
    expect(createChildPath("/models/users/new", teams(), PANEL, "a/b,c")).toBe(
      "/models/users/new?related_to=teams.members&parent=a%2Fb%2Cc",
    );
  });

  it("resolves only a declared panel whose child is this model", () => {
    const search = (query: string) => new URLSearchParams(query);
    expect(parentLink(search("related_to=teams.members&parent=3"), child, models)).toMatchObject({
      panel: PANEL,
      key: "3",
    });
    for (const query of [
      "related_to=teams.members", // no parent
      "parent=3", // no panel
      "related_to=teams&parent=3", // no relationship
      "related_to=.members&parent=3",
      "related_to=teams.other&parent=3", // undeclared panel
      "related_to=ghosts.members&parent=3", // unknown parent model
    ]) {
      expect(parentLink(search(query), child, models)).toBeNull();
    }
    // A panel of another child does not prefill this one.
    const other = testModel({ identity: "tickets" });
    expect(parentLink(search("related_to=teams.members&parent=3"), other, models)).toBeNull();
  });
});

describe("related panel", () => {
  it("lists this record's children with their own list columns", async () => {
    const { get } = setup("/models/teams/items/3");
    const panel = await screen.findByRole("region", { name: "Users" });
    const table = await within(panel).findByRole("table", { name: "Users" });
    // The FK column always names this parent: it is left out.
    expect(within(table).queryByRole("columnheader", { name: "Team" })).toBeNull();
    expect(within(table).getByRole("columnheader", { name: "Email" })).toBeVisible();
    expect(within(table).getByRole("link", { name: "7" })).toHaveAttribute(
      "href",
      "/models/users/items/7",
    );
    expect(within(panel).getByText("2 records")).toBeVisible();
    expect(get).toHaveBeenCalledWith("/models/users/items", {
      params: { related_to: "teams.members", parent: "3", page: 1, page_size: 10, q: undefined },
      signal: expect.any(AbortSignal) as AbortSignal,
    });
  });

  it("offers Add with the parent prefilled when the child can be created", async () => {
    setup("/models/teams/items/3");
    const panel = await screen.findByRole("region", { name: "Users" });
    expect(within(panel).getByRole("link", { name: "Add user" })).toHaveAttribute(
      "href",
      "/models/users/new?related_to=teams.members&parent=3",
    );
  });

  it("hides Add and search the child does not allow", async () => {
    setup("/models/teams/items/3", {
      child: testModel({
        search_fields: [],
        permissions: { view: true, create: false, edit: true, delete: true },
      }),
    });
    const panel = await screen.findByRole("region", { name: "Users" });
    await within(panel).findByRole("table");
    expect(within(panel).queryByRole("link", { name: /Add/ })).toBeNull();
    expect(within(panel).queryByRole("searchbox")).toBeNull();
  });

  it("searches the children and starts again from page 1", async () => {
    const seen: unknown[] = [];
    setup("/models/teams/items/3", {
      members: (params) => {
        seen.push(params);
        return Promise.resolve({
          items: [member(7, "ann@example.com")],
          total: 25,
          page: Number(params?.page ?? 1),
          page_size: PANEL_PAGE_SIZE,
        });
      },
    });
    const panel = await screen.findByRole("region", { name: "Users" });
    await userEvent.click(await within(panel).findByRole("button", { name: "Next page" }));
    await waitFor(() => {
      expect(seen).toContainEqual(expect.objectContaining({ page: 2 }));
    });
    await userEvent.type(within(panel).getByRole("searchbox"), "ann");
    await waitFor(() => {
      expect(seen.at(-1)).toMatchObject({ page: 1, q: "ann", parent: "3" });
    });
  });

  it("says when there are no children", async () => {
    setup("/models/teams/items/3", {
      members: () => Promise.resolve({ items: [], total: 0, page: 1, page_size: 10 }),
    });
    const panel = await screen.findByRole("region", { name: "Users" });
    expect(await within(panel).findByText("No users yet.")).toBeVisible();
  });

  it("reports a failed load and retries", async () => {
    let calls = 0;
    setup("/models/teams/items/3", {
      members: () => {
        calls += 1;
        return calls === 1
          ? Promise.reject(new ApiError(500, "internal_error", "Boom."))
          : Promise.resolve({ items: [member(7, "a@x.io")], total: 1, page: 1, page_size: 10 });
      },
    });
    const panel = await screen.findByRole("region", { name: "Users" });
    expect(await within(panel).findByRole("alert")).toHaveTextContent("Could not load users.");
    await userEvent.click(within(panel).getByRole("button", { name: "Try again" }));
    expect(await within(panel).findByRole("table")).toBeVisible();
  });

  it("says when the children cannot be viewed", async () => {
    setup("/models/teams/items/3", {
      members: () => Promise.reject(new ApiError(403, "forbidden", "Forbidden.")),
    });
    const panel = await screen.findByRole("region", { name: "Users" });
    expect(await within(panel).findByRole("alert")).toHaveTextContent(
      "You cannot view these users.",
    );
  });

  it("never asks for the children of a deleted parent", async () => {
    const remove = vi.fn().mockResolvedValue(undefined);
    const { get, router, queryClient } = setup("/models/teams/items/3", {
      client: { delete: remove },
    });
    // Another list (not this record's panel) is cached as well.
    const other = ["list", "users", { page: 1 }];
    queryClient.setQueryData(other, { items: [], total: 0, page: 1, page_size: 2 });
    const panel = await screen.findByRole("region", { name: "Users" });
    await within(panel).findByRole("table");
    const listCalls = () => get.mock.calls.filter(([url]) => url === "/models/users/items").length;
    const before = listCalls();
    await userEvent.click(screen.getByRole("button", { name: "Delete" }));
    await userEvent.click(
      within(screen.getByRole("dialog")).getByRole("button", { name: "Delete" }),
    );
    await waitFor(() => {
      expect(router.state.location.pathname).toBe("/models/teams");
    });
    expect(remove).toHaveBeenCalledWith("/models/teams/items/3");
    expect(listCalls()).toBe(before); // the delete invalidated lists: no refetch here
    expect(queryClient.getQueryState(other)?.isInvalidated).toBe(true);
    // Leaving the deleted record drops its panels' lists.
    const panels = queryClient
      .getQueryCache()
      .findAll({ queryKey: ["list", "users"] })
      .filter((query) => JSON.stringify(query.queryKey).includes("related_to"));
    expect(panels).toEqual([]);
  });

  it("shows no panel for a child missing from meta", async () => {
    const { get } = setup("/models/teams/items/3", { child: null });
    expect(await screen.findByRole("heading", { name: "Team 3" })).toBeVisible();
    expect(screen.queryByRole("region", { name: "Users" })).toBeNull();
    expect(get).not.toHaveBeenCalledWith("/models/users/items", expect.anything());
  });
});

describe("create from a related panel", () => {
  const PATH = "/models/users/new?related_to=teams.members&parent=3";

  it("prefills and locks the parent, then returns to it", async () => {
    const post = vi.fn().mockResolvedValue(member(9, "new@example.com"));
    const { router } = setup(PATH, { client: { post } });
    expect(await screen.findByRole("heading", { name: "Add user" })).toBeVisible();
    expect(screen.getByRole("link", { name: "Team 3" })).toHaveAttribute(
      "href",
      "/models/teams/items/3",
    );
    const team = screen.getByRole("combobox", { name: "Team" });
    expect(team).toBeDisabled();
    expect(team).toHaveValue("Team 3");
    await userEvent.type(screen.getByLabelText("Email"), "new@example.com");
    await userEvent.click(screen.getByRole("button", { name: "Create user" }));
    await waitFor(() => {
      expect(router.state.location.pathname).toBe("/models/teams/items/3");
    });
    expect(post).toHaveBeenCalledWith(
      "/models/users/items",
      expect.objectContaining({ email: "new@example.com", team_id: 3 }),
    );
  });

  it("opens the plain form when the pair names no panel of this model", async () => {
    setup("/models/users/new?related_to=teams.other&parent=3");
    expect(await screen.findByRole("heading", { name: "Add user" })).toBeVisible();
    expect(screen.getByRole("combobox", { name: "Team" })).toBeEnabled();
    expect(screen.getByRole("link", { name: "Users" })).toHaveAttribute("href", "/models/users");
  });

  it("refuses to prefill a parent that cannot be loaded", async () => {
    setup(PATH, { team: () => Promise.reject(new ApiError(404, "not_found", "Not found.")) });
    expect(await screen.findByRole("alert")).toHaveTextContent("This team was not found.");
    expect(screen.queryByRole("button", { name: "Create user" })).toBeNull();
  });

  it("reports other parent load failures", async () => {
    setup(PATH, { team: () => Promise.reject(new ApiError(500, "internal_error", "Boom.")) });
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Could not load this team. Try again later.",
    );
  });

  it("keeps the disabled message when the child cannot be created", async () => {
    setup(PATH, {
      child: testModel({ permissions: { view: true, create: false, edit: true, delete: true } }),
    });
    expect(await screen.findByRole("alert")).toHaveTextContent("Adding users is disabled.");
  });
});

describe("several panels and other keys", () => {
  const tickets = testModel({
    identity: "tickets",
    name: "Ticket",
    name_plural: "Tickets",
    list_display: ["id", "email"],
    search_fields: ["email"],
  });
  const both = teams({
    related: [
      PANEL,
      { name: "tickets", label: "Tickets", target_identity: "tickets", fk_field: "team_id" },
    ],
  });

  it("names each panel's search box and pagination", async () => {
    setup("/models/teams/items/3", {
      parent: both,
      others: [tickets],
      responses: {
        "/models/tickets/items": () =>
          Promise.resolve({ items: [member(5, "t@x.io")], total: 1, page: 1, page_size: 10 }),
      },
    });
    expect(await screen.findByRole("searchbox", { name: "Search users" })).toBeVisible();
    expect(screen.getByRole("searchbox", { name: "Search tickets" })).toBeVisible();
    expect(screen.getByRole("search", { name: "Search users" })).toBeVisible();
    expect(await screen.findByRole("navigation", { name: "Users pages" })).toBeVisible();
    expect(await screen.findByRole("navigation", { name: "Tickets pages" })).toBeVisible();
    expect(screen.getByRole("table", { name: "Tickets" })).toBeVisible();
  });

  it("goes back to the last page when children vanish from this one", async () => {
    const seen: number[] = [];
    let total = 25;
    const { queryClient } = setup("/models/teams/items/3", {
      members: (params) => {
        const page = Number(params?.page ?? 1);
        seen.push(page);
        const last = Math.ceil(total / PANEL_PAGE_SIZE);
        const items = page <= last ? [member(page, `p${String(page)}@x.io`)] : [];
        return Promise.resolve({ items, total, page, page_size: PANEL_PAGE_SIZE });
      },
    });
    const panel = await screen.findByRole("region", { name: "Users" });
    await userEvent.click(await within(panel).findByRole("button", { name: "Last page" }));
    await waitFor(() => {
      expect(seen).toContain(3);
    });
    total = 15; // ten children deleted elsewhere
    await queryClient.invalidateQueries({ queryKey: ["list"] });
    await waitFor(() => {
      expect(seen.at(-1)).toBe(2);
    });
    expect(await within(panel).findByRole("link", { name: "2" })).toBeVisible();
  });

  it("stays on a last page the server keeps answering empty", async () => {
    const seen: number[] = [];
    setup("/models/teams/items/3", {
      members: (params) => {
        const page = Number(params?.page ?? 1);
        seen.push(page);
        const items = page < 3 ? [member(page, `p${String(page)}@x.io`)] : [];
        return Promise.resolve({ items, total: 25, page, page_size: PANEL_PAGE_SIZE });
      },
    });
    const panel = await screen.findByRole("region", { name: "Users" });
    await userEvent.click(await within(panel).findByRole("button", { name: "Last page" }));
    // No render loop: the panel stays, says the page is empty, and leads back.
    expect(await within(panel).findByText("This page is empty.")).toBeVisible();
    expect(screen.getByRole("heading", { name: "Team 3" })).toBeVisible();
    expect(seen.filter((page) => page === 3)).toHaveLength(1);
    await userEvent.click(within(panel).getByRole("button", { name: "First page" }));
    expect(await within(panel).findByRole("link", { name: "1" })).toBeVisible();
  });

  it("reloads a first page that came back empty", async () => {
    let calls = 0;
    setup("/models/teams/items/3", {
      members: () => {
        calls += 1;
        const items = calls === 1 ? [] : [member(7, "ann@example.com")];
        return Promise.resolve({ items, total: 1, page: 1, page_size: PANEL_PAGE_SIZE });
      },
    });
    const panel = await screen.findByRole("region", { name: "Users" });
    expect(await within(panel).findByText("This page is empty.")).toBeVisible();
    await userEvent.click(within(panel).getByRole("button", { name: "Reload" }));
    expect(await within(panel).findByRole("link", { name: "7" })).toBeVisible();
  });

  it("returns to the parent, not a copy of it, after adding from the panel", async () => {
    const post = vi.fn().mockResolvedValue(member(9, "new@example.com"));
    const { router } = setup("/models/teams/items/3", { client: { post } });
    const panel = await screen.findByRole("region", { name: "Users" });
    await userEvent.click(within(panel).getByRole("link", { name: "Add user" }));
    await userEvent.type(await screen.findByLabelText("Email"), "new@example.com");
    await userEvent.click(screen.getByRole("button", { name: "Create user" }));
    await waitFor(() => {
      expect(router.state.location.pathname).toBe("/models/teams/items/3");
    });
    expect(router.state.historyAction).toBe("POP");
  });

  it("prefills a parent whose key is a string with escapes", async () => {
    const key = "x y/z,1";
    const named = teams({
      fields: [
        testField({ name: "id", label: "ID", type: "string", primary_key: true }),
        testField({ name: "name", label: "Name" }),
      ],
    });
    const child = testModel({
      fields: testModel().fields.map((field) =>
        field.name === "team_id"
          ? testField({
              ...field,
              relation: { target_identity: "teams", target_field: "id", value_type: "string" },
            })
          : field,
      ),
    });
    const post = vi.fn().mockResolvedValue(member(9, "new@example.com"));
    const query = new URLSearchParams({ related_to: "teams.members", parent: key });
    const { router } = setup(`/models/users/new?${query.toString()}`, {
      parent: named,
      child,
      client: { post },
      responses: {
        [`/models/teams/items/${encodeURIComponent(key)}`]: () =>
          Promise.resolve({ ...TEAM, pk: key, data: { id: key, name: "Core" } }),
      },
    });
    const back = await screen.findByRole("link", { name: `Team ${key}` });
    expect(back).toHaveAttribute("href", `/models/teams/items/${encodeURIComponent(key)}`);
    await userEvent.type(screen.getByLabelText("Email"), "new@example.com");
    await userEvent.click(screen.getByRole("button", { name: "Create user" }));
    await waitFor(() => {
      expect(router.state.location.pathname).toBe(`/models/teams/items/${encodeURIComponent(key)}`);
    });
    expect(post).toHaveBeenCalledWith(
      "/models/users/items",
      expect.objectContaining({ team_id: key }),
    );
  });
});
