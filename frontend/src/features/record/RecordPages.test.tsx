import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { ApiError, type ApiClient } from "@/api/client";
import type { MetaResponse, ModelMeta, Row } from "@/api/contract.gen";
import { ModelListRoute } from "@/features/list/ListPage";
import { getToasts, toast } from "@/lib/toast";
import { SKIP_GUARD, hasUnsavedChanges } from "@/lib/unsaved";
import { testField, testModel } from "@/test/fixtures";
import { fakeClient, renderRoutes } from "@/test/render";

import { CreateRoute, RecordRoute } from "./RecordPages";

function model(overrides: Partial<ModelMeta> = {}): ModelMeta {
  const base = testModel();
  return {
    ...base,
    fields: base.fields.map((field) =>
      field.name === "email" ? testField({ ...field, required: true, max_length: 50 }) : field,
    ),
    ...overrides,
  };
}

const ROW: Row = {
  pk: "7",
  data: { id: 7, email: "ann@example.com", is_active: true, status: "TODO", team_id: 1 },
  labels: { team_id: "Core" },
  many_labels: {},
  truncated: [],
};

const routes = [
  { path: "/models/:identity", element: <ModelListRoute /> },
  { path: "/models/:identity/new", element: <CreateRoute /> },
  { path: "/models/:identity/items/:pk", element: <RecordRoute /> },
];

function setup(
  path: string,
  options: {
    meta?: ModelMeta;
    client?: Partial<ApiClient>;
    row?: Row;
    others?: ModelMeta[];
    responses?: Record<string, unknown>;
  } = {},
) {
  const row = options.row ?? ROW;
  const meta: MetaResponse = {
    schema_version: "1",
    version: "0",
    title: "Admin",
    show_powered_by: true,
    max_action_keys: 100,
    max_export_rows: 10_000,
    user: { id: "1", username: "admin" },
    capabilities: { change_password: false, sign_out_everywhere: false },
    models: [options.meta ?? model(), ...(options.others ?? [])],
  };
  const get = vi.fn((url: string) => {
    if (url === "/meta") return Promise.resolve(meta);
    if (options.responses !== undefined && url in options.responses) {
      return Promise.resolve(options.responses[url]);
    }
    if (url === `/models/users/items/${row.pk}`) return Promise.resolve(row);
    if (url.endsWith("/links")) return Promise.resolve({ items: [] });
    if (url === "/models/users/items")
      return Promise.resolve({ items: [ROW], total: 1, page: 1, page_size: 2 });
    return Promise.reject(new ApiError(404, "not_found", "Not found."));
  });
  const client = fakeClient({ get: get as unknown as ApiClient["get"], ...options.client });
  return { ...renderRoutes(routes, { client, path }), get };
}

afterEach(() => {
  toast.clear();
});

describe("page titles (#155)", () => {
  // TEST_CONFIG's admin title.
  const ADMIN = "FastStudio (dev)";

  it.each([
    ["/models/users", "Users"],
    ["/models/users/new", "Add user"],
    ["/models/users/items/7", "User 7"],
    ["/models/users/items/404", "Page not found"],
    ["/models/nothing", "Not found or no access"],
  ])("%s is titled %s", async (path, page) => {
    setup(path);
    expect(await screen.findByRole("heading", { level: 1, name: page })).toBeVisible();
    expect(document.title).toBe(`${page} · ${ADMIN}`);
  });
});

describe("create", () => {
  it("shows only writable fields and validates before sending", async () => {
    const post = vi.fn();
    setup("/models/users/new", { client: { post } });
    expect(await screen.findByRole("heading", { name: "Add user" })).toBeVisible();
    expect(screen.queryByLabelText("ID")).toBeNull(); // readonly primary key
    await userEvent.click(screen.getByRole("button", { name: "Create user" }));
    expect(await screen.findByText("This field is required.")).toBeVisible();
    expect(screen.getByRole("alert")).toHaveTextContent("Please fix the highlighted fields.");
    expect(screen.getByLabelText(/Email/)).toHaveFocus();
    expect(screen.getByLabelText(/Email/)).toHaveAttribute("aria-invalid", "true");
    expect(post).not.toHaveBeenCalled();
  });

  it("sends the typed values and opens the new record", async () => {
    const post = vi.fn().mockResolvedValue(ROW);
    const { router } = setup("/models/users/new", { client: { post } });
    await userEvent.type(await screen.findByLabelText(/Email/), "ann@example.com");
    await userEvent.click(screen.getByLabelText("Is active"));
    await userEvent.selectOptions(screen.getByLabelText("Status"), "Done");
    await userEvent.click(screen.getByRole("button", { name: "Create user" }));
    await waitFor(() => {
      expect(router.state.location.pathname).toBe("/models/users/items/7");
    });
    expect(post).toHaveBeenCalledWith("/models/users/items", {
      email: "ann@example.com",
      is_active: true,
      status: "DONE",
    });
    expect(getToasts().map((t) => t.message)).toContain("User created.");
  });

  it("shows server validation errors next to their fields", async () => {
    const post = vi.fn().mockRejectedValue(
      new ApiError(422, "validation_error", "Invalid input.", [
        { loc: ["email"], msg: "Value already used", type: "value_error" },
        { loc: ["body"], msg: "Something else.", type: "x" },
      ]),
    );
    setup("/models/users/new", { client: { post } });
    await userEvent.type(await screen.findByLabelText(/Email/), "ann@example.com");
    await userEvent.click(screen.getByRole("button", { name: "Create user" }));
    expect(await screen.findByText("Value already used")).toBeVisible();
    expect(screen.getByRole("alert")).toHaveTextContent("Something else.");
    // Editing the field clears its error.
    await userEvent.type(screen.getByLabelText(/Email/), "x");
    expect(screen.queryByText("Value already used")).toBeNull();
  });

  it("explains when creating is disabled", async () => {
    setup("/models/users/new", {
      meta: model({ permissions: { view: true, create: false, edit: true, delete: true } }),
    });
    expect(await screen.findByRole("alert")).toHaveTextContent("Adding users is disabled.");
    expect(screen.queryByRole("button", { name: /Create/ })).toBeNull();
  });
});

describe("edit", () => {
  it("loads the record and sends only changed fields", async () => {
    const patch = vi
      .fn()
      .mockResolvedValue({ ...ROW, data: { ...ROW.data, email: "bob@example.com" } });
    setup("/models/users/items/7", { client: { patch } });
    const email = await screen.findByLabelText(/Email/);
    expect(email).toHaveValue("ann@example.com");
    expect(screen.getByLabelText("ID")).toBeDisabled();
    expect(screen.getByRole("combobox", { name: "Team" })).toHaveValue("Core");
    const save = screen.getByRole("button", { name: "Save changes" });
    expect(save).toBeEnabled(); // always reachable (#158)
    await userEvent.clear(email);
    await userEvent.type(email, "bob@example.com");
    await userEvent.click(save);
    await waitFor(() => {
      expect(patch).toHaveBeenCalledWith("/models/users/items/7", { email: "bob@example.com" });
    });
    expect(getToasts().map((t) => t.message)).toContain("Changes saved.");
    // Saved: the form starts again from the saved record, so nothing is left to send.
    toast.clear();
    await userEvent.click(screen.getByRole("button", { name: "Save changes" }));
    expect(getToasts().map((t) => t.message)).toEqual(["No changes to save."]);
    expect(patch).toHaveBeenCalledOnce();
  });

  it("reports an unchanged form without a request (#158)", async () => {
    const patch = vi.fn();
    setup("/models/users/items/7", { client: { patch } });
    const email = await screen.findByLabelText(/Email/);
    const save = screen.getByRole("button", { name: "Save changes" });
    expect(save).toBeEnabled();
    await userEvent.click(save);
    expect(getToasts()).toEqual([
      expect.objectContaining({ variant: "info", message: "No changes to save." }),
    ]);
    // A change typed and undone is no change either.
    await userEvent.type(email, "x");
    await userEvent.type(email, "{Backspace}");
    await userEvent.click(save);
    expect(getToasts().map((t) => t.message)).toEqual([
      "No changes to save.",
      "No changes to save.",
    ]);
    expect(patch).not.toHaveBeenCalled();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("is read-only when editing is disabled", async () => {
    setup("/models/users/items/7", {
      meta: model({ permissions: { view: true, create: true, edit: false, delete: false } }),
    });
    expect(await screen.findByLabelText(/Email/)).toBeDisabled();
    expect(screen.queryByRole("button", { name: "Save changes" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Delete" })).toBeNull();
  });

  it("shows the access page when the server refuses the record (403)", async () => {
    setup("/models/users/items/7", {
      client: {
        get: vi.fn((url: string) =>
          url === "/meta"
            ? Promise.resolve({
                schema_version: "1",
                version: "0",
                title: "Admin",
                show_powered_by: true,
                max_action_keys: 100,
                user: { id: "1", username: "admin" },
                capabilities: { change_password: false, sign_out_everywhere: false },
                models: [model()],
              })
            : Promise.reject(new ApiError(403, "forbidden", "Forbidden.")),
        ) as unknown as ApiClient["get"],
      },
    });
    expect(await screen.findByRole("heading", { name: "Not found or no access" })).toBeVisible();
  });

  it("shows not found for a missing record", async () => {
    setup("/models/users/items/404");
    expect(await screen.findByRole("heading", { name: "Page not found" })).toBeVisible();
  });
});

describe("delete", () => {
  it("asks for confirmation, deletes and returns to the list", async () => {
    const del = vi.fn().mockResolvedValue(undefined);
    const { router, get } = setup("/models/users/items/7", { client: { delete: del } });
    await userEvent.click(await screen.findByRole("button", { name: "Delete" }));
    const dialog = screen.getByRole("dialog", { name: "Delete User 7?" });
    await userEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
    expect(del).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Delete" }));
    await userEvent.click(
      within(screen.getByRole("dialog")).getByRole("button", { name: "Delete" }),
    );
    await waitFor(() => {
      expect(router.state.location.pathname).toBe("/models/users");
    });
    expect(del).toHaveBeenCalledWith("/models/users/items/7");
    expect(getToasts().map((t) => t.message)).toContain("User 7 deleted.");
    // The deleted record is never fetched again (that would 404).
    expect(get.mock.calls.filter(([url]) => url === "/models/users/items/7")).toHaveLength(1);
  });

  it("drops the deleted record from the cache only after its page is gone", async () => {
    // React Router applies navigations in a transition: `navigate()` can resolve
    // while the record page is still mounted, and a mounted page whose query is
    // removed fetches the deleted record again (a 404 in the console; CI E2E).
    const del = vi.fn().mockResolvedValue(undefined);
    const { router, queryClient } = setup("/models/users/items/7", { client: { delete: del } });
    const pageMountedAtRemoval: boolean[] = [];
    const removeQueries = queryClient.removeQueries.bind(queryClient);
    vi.spyOn(queryClient, "removeQueries").mockImplementation((filters) => {
      if (JSON.stringify(filters?.queryKey) === JSON.stringify(["item", "users", "7"])) {
        pageMountedAtRemoval.push(screen.queryByRole("heading", { name: "User 7" }) !== null);
      }
      removeQueries(filters);
    });
    await userEvent.click(await screen.findByRole("button", { name: "Delete" }));
    await userEvent.click(
      within(screen.getByRole("dialog")).getByRole("button", { name: "Delete" }),
    );
    await waitFor(() => {
      expect(router.state.location.pathname).toBe("/models/users");
    });
    await waitFor(() => {
      expect(pageMountedAtRemoval).toEqual([false]);
    });
    expect(queryClient.getQueryData(["item", "users", "7"])).toBeUndefined();
  });

  it("reports a refused delete and stays on the record", async () => {
    const del = vi
      .fn()
      .mockRejectedValue(new ApiError(409, "conflict", "Cannot delete: related records exist."));
    const { router } = setup("/models/users/items/7", { client: { delete: del } });
    await userEvent.click(await screen.findByRole("button", { name: "Delete" }));
    await userEvent.click(
      within(screen.getByRole("dialog")).getByRole("button", { name: "Delete" }),
    );
    await waitFor(() => {
      expect(getToasts().map((t) => t.message)).toContain("Cannot delete: related records exist.");
    });
    expect(router.state.location.pathname).toBe("/models/users/items/7");
  });
});

describe("unsaved changes", () => {
  it("asks before leaving and can stay or discard", async () => {
    const { router } = setup("/models/users/items/7");
    await userEvent.type(await screen.findByLabelText(/Email/), "x");
    await userEvent.click(screen.getByRole("link", { name: "Users" }));
    const dialog = await screen.findByRole("dialog", { name: "Leave this page?" });
    await userEvent.click(within(dialog).getByRole("button", { name: "Stay" }));
    expect(router.state.location.pathname).toBe("/models/users/items/7");
    expect(screen.getByLabelText(/Email/)).toHaveValue("ann@example.comx");
    await userEvent.click(screen.getByRole("link", { name: "Users" }));
    await userEvent.click(
      within(await screen.findByRole("dialog", { name: "Leave this page?" })).getByRole("button", {
        name: "Discard changes",
      }),
    );
    await waitFor(() => {
      expect(router.state.location.pathname).toBe("/models/users");
    });
  });
});

describe("guard exceptions", () => {
  it("deleting a record with unsaved edits goes straight to the list", async () => {
    const del = vi.fn().mockResolvedValue(undefined);
    const { router } = setup("/models/users/items/7", { client: { delete: del } });
    await userEvent.type(await screen.findByLabelText(/Email/), "x");
    expect(hasUnsavedChanges()).toBe(true);
    await userEvent.click(screen.getByRole("button", { name: "Delete" }));
    await userEvent.click(
      within(screen.getByRole("dialog")).getByRole("button", { name: "Delete" }),
    );
    await waitFor(() => {
      expect(router.state.location.pathname).toBe("/models/users");
    });
    expect(screen.queryByRole("dialog", { name: "Leave this page?" })).toBeNull();
    expect(hasUnsavedChanges()).toBe(false); // the form unmounted
  });

  it("auth redirects pass the guard (the session is gone)", async () => {
    const { router } = setup("/models/users/items/7");
    await userEvent.type(await screen.findByLabelText(/Email/), "x");
    await act(() => router.navigate("/models/users", { replace: true, state: SKIP_GUARD }));
    expect(router.state.location.pathname).toBe("/models/users");
    expect(screen.queryByRole("dialog", { name: "Leave this page?" })).toBeNull();
  });

  it("the skip flag never applies to back/forward (history keeps location state)", async () => {
    const { router } = setup("/models/users/items/7");
    await screen.findByLabelText(/Email/);
    // A list entry that was reached with SKIP_GUARD (e.g. after a delete)...
    await act(() => router.navigate("/models/users", { state: SKIP_GUARD }));
    await act(() => router.navigate("/models/users/items/7"));
    await userEvent.type(await screen.findByLabelText(/Email/), "x");
    // ...must not let Back discard new edits silently.
    await act(() => router.navigate(-1));
    expect(await screen.findByRole("dialog", { name: "Leave this page?" })).toBeVisible();
    expect(router.state.location.pathname).toBe("/models/users/items/7");
  });

  it("moves focus to the first field the server rejected", async () => {
    const patch = vi
      .fn()
      .mockRejectedValue(
        new ApiError(422, "validation_error", "Invalid input.", [
          { loc: ["email"], msg: "Already taken", type: "value_error" },
        ]),
      );
    setup("/models/users/items/7", { client: { patch } });
    const email = await screen.findByLabelText(/Email/);
    await userEvent.type(email, "x");
    await userEvent.click(screen.getByRole("button", { name: "Save changes" }));
    expect(await screen.findByText("Already taken")).toBeVisible();
    expect(email).toHaveFocus();
  });
});

describe("list integration", () => {
  it("links records and offers to add one", async () => {
    setup("/models/users");
    expect(await screen.findByRole("link", { name: "7" })).toHaveAttribute(
      "href",
      "/models/users/items/7",
    );
    expect(screen.getByRole("link", { name: "Add user" })).toHaveAttribute(
      "href",
      "/models/users/new",
    );
  });
});

describe("own account (ADR-0009)", () => {
  // The signed-in admin is user "1" (see setup's /meta).
  const OWN: Row = { ...ROW, pk: "1", data: { ...ROW.data, id: 1 } };
  const accounts = () =>
    model({ account: { protected_fields: ["is_active"], admin_flag: null, set_password: false } });

  it("locks the protected fields and hides delete on the admin's own record", async () => {
    const patch = vi.fn().mockResolvedValue(OWN);
    setup("/models/users/items/1", { meta: accounts(), row: OWN, client: { patch } });
    expect(await screen.findByRole("heading", { name: "User 1" })).toBeVisible();
    expect(screen.getByLabelText("Is active")).toBeDisabled();
    expect(screen.getByText(/This is your account/)).toBeVisible();
    expect(screen.queryByRole("button", { name: "Delete" })).toBeNull();
    const email = screen.getByLabelText(/Email/);
    await userEvent.clear(email);
    await userEvent.type(email, "me@example.com");
    await userEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => {
      expect(patch).toHaveBeenCalledWith("/models/users/items/1", { email: "me@example.com" });
    });
  });

  it("only explains the hidden delete when no field is protected or editing is off", async () => {
    const cases = [
      model({ account: { protected_fields: [], admin_flag: null, set_password: false } }),
      model({
        account: { protected_fields: ["is_active"], admin_flag: null, set_password: false },
        permissions: { view: true, create: true, edit: false, delete: true },
      }),
    ];
    for (const meta of cases) {
      const { unmount } = setup("/models/users/items/1", { meta, row: OWN });
      expect(
        await screen.findByText("This is your account: you cannot delete it here."),
      ).toBeVisible();
      expect(screen.queryByText(/sign-in status/)).toBeNull();
      expect(screen.queryByRole("button", { name: "Delete" })).toBeNull();
      unmount();
    }
  });

  it("shows no hint when the record cannot be edited or deleted anyway", async () => {
    const meta = model({
      account: { protected_fields: ["is_active"], admin_flag: null, set_password: false },
      permissions: { view: true, create: true, edit: false, delete: false },
    });
    setup("/models/users/items/1", { meta, row: OWN });
    expect(await screen.findByRole("heading", { name: "User 1" })).toBeVisible();
    expect(screen.queryByText(/This is your account/)).toBeNull();
  });

  it("keeps other accounts fully editable", async () => {
    setup("/models/users/items/7", { meta: accounts() });
    expect(await screen.findByRole("heading", { name: "User 7" })).toBeVisible();
    expect(screen.getByLabelText("Is active")).toBeEnabled();
    expect(screen.queryByText(/This is your account/)).toBeNull();
    expect(screen.getByRole("button", { name: "Delete" })).toBeVisible();
  });

  it("does nothing special on models that do not hold accounts", async () => {
    setup("/models/users/items/1", { row: OWN });
    expect(await screen.findByRole("heading", { name: "User 1" })).toBeVisible();
    expect(screen.getByLabelText("Is active")).toBeEnabled();
    expect(screen.getByRole("button", { name: "Delete" })).toBeVisible();
  });

  it("shows the server's refusal when the UI was out of date", async () => {
    const patch = vi
      .fn()
      .mockRejectedValue(
        new ApiError(409, "self_lockout", "You cannot change your own active or admin status."),
      );
    setup("/models/users/items/1", { row: OWN, client: { patch } });
    await userEvent.click(await screen.findByLabelText("Is active"));
    await userEvent.click(screen.getByRole("button", { name: "Save changes" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "You cannot change your own active or admin status.",
    );
  });
});

describe("protected accounts (ADR-0031 §2)", () => {
  const accounts = () =>
    model({ account: { protected_fields: ["is_active"], admin_flag: null, set_password: true } });
  const PROTECTED: Row = { ...ROW, account_protected: true };
  const PROTECTED_MESSAGE = "This account is protected and cannot be changed here.";

  it("shows a protected account read-only with a badge, without delete or set-password", async () => {
    setup("/models/users/items/7", { meta: accounts(), row: PROTECTED });
    expect(await screen.findByRole("heading", { name: "User 7" })).toBeVisible();
    expect(screen.getByText("Protected account")).toBeVisible();
    expect(
      screen.getByText(
        "This account is protected: it cannot be edited, deleted or given a new password here.",
      ),
    ).toBeVisible();
    expect(screen.getByLabelText(/Email/)).toBeDisabled();
    expect(screen.getByLabelText("Is active")).toBeDisabled();
    expect(screen.queryByRole("button", { name: "Save changes" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Delete" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Set password" })).toBeNull();
  });

  it("replaces the own-account hint on the admin's own protected record", async () => {
    const own: Row = { ...PROTECTED, pk: "1", data: { ...ROW.data, id: 1 } };
    setup("/models/users/items/1", { meta: accounts(), row: own });
    expect(await screen.findByRole("heading", { name: "User 1" })).toBeVisible();
    expect(screen.getByText("Protected account")).toBeVisible();
    expect(screen.queryByText(/This is your account/)).toBeNull();
    expect(screen.queryByRole("button", { name: "Save changes" })).toBeNull();
  });

  it("keeps unprotected accounts editable, with delete and set-password", async () => {
    setup("/models/users/items/7", { meta: accounts(), row: { ...ROW, account_protected: false } });
    expect(await screen.findByRole("heading", { name: "User 7" })).toBeVisible();
    expect(screen.queryByText("Protected account")).toBeNull();
    expect(screen.getByLabelText(/Email/)).toBeEnabled();
    expect(screen.getByRole("button", { name: "Save changes" })).toBeVisible();
    expect(screen.getByRole("button", { name: "Delete" })).toBeVisible();
    expect(screen.getByRole("button", { name: "Set password" })).toBeVisible();
  });

  it("shows the server's refusal of a save when the page was out of date", async () => {
    const patch = vi
      .fn()
      .mockRejectedValue(new ApiError(409, "protected_account", PROTECTED_MESSAGE));
    setup("/models/users/items/7", { meta: accounts(), client: { patch } });
    const email = await screen.findByLabelText(/Email/);
    await userEvent.clear(email);
    await userEvent.type(email, "new@example.com");
    await userEvent.click(screen.getByRole("button", { name: "Save changes" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(PROTECTED_MESSAGE);
  });

  it("shows the server's refusal of a delete when the page was out of date", async () => {
    const del = vi
      .fn()
      .mockRejectedValue(new ApiError(409, "protected_account", PROTECTED_MESSAGE));
    setup("/models/users/items/7", { meta: accounts(), client: { delete: del } });
    await userEvent.click(await screen.findByRole("button", { name: "Delete" }));
    const dialog = await screen.findByRole("dialog");
    await userEvent.click(within(dialog).getByRole("button", { name: "Delete" }));
    await waitFor(() => {
      expect(getToasts()).toContainEqual(
        expect.objectContaining({ variant: "error", message: PROTECTED_MESSAGE }),
      );
    });
    expect(screen.getByRole("heading", { name: "User 7" })).toBeVisible();
  });
});

describe("many-to-many fields", () => {
  const groups = testField({
    name: "groups",
    label: "Groups",
    type: "many_to_many",
    default: [],
    has_default: true,
    max_items: 2,
    relation: { target_identity: "groups", target_field: "id", value_type: "integer" },
  });
  const withGroups = () => {
    const base = model();
    return { ...base, fields: [...base.fields, groups] };
  };
  const row: Row = {
    ...ROW,
    data: { ...ROW.data, groups: [1] },
    many_labels: { groups: { "1": "Staff" } },
  };
  const choices = {
    "/models/users/fields/groups/choices": {
      items: [
        { value: "1", label: "Staff" },
        { value: "2", label: "Ops" },
      ],
      total: 2,
    },
  };

  it("edits the set and sends the whole new list", async () => {
    const patch = vi.fn().mockResolvedValue({ ...row, data: { ...row.data, groups: [1, 2] } });
    setup("/models/users/items/7", {
      meta: withGroups(),
      row,
      client: { patch },
      responses: choices,
    });
    const chips = await screen.findByRole("list", { name: "Selected Groups" });
    expect(within(chips).getByText("Staff")).toBeVisible();
    await userEvent.click(screen.getByRole("combobox", { name: "Groups" }));
    await userEvent.click(await screen.findByRole("option", { name: /Ops/ }));
    await userEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => {
      expect(patch).toHaveBeenCalledWith("/models/users/items/7", { groups: [1, 2] });
    });
  });

  it("leaves an unchanged set out of the PATCH", async () => {
    const patch = vi.fn().mockResolvedValue(row);
    setup("/models/users/items/7", { meta: withGroups(), row, client: { patch } });
    const email = await screen.findByLabelText(/Email/);
    await userEvent.type(email, "x");
    await userEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => {
      expect(patch).toHaveBeenCalledWith("/models/users/items/7", { email: "ann@example.comx" });
    });
  });

  it("shows a truncated field read-only, explains why, and never sends it", async () => {
    const patch = vi.fn().mockResolvedValue(row);
    setup("/models/users/items/7", {
      meta: withGroups(),
      row: { ...row, truncated: ["groups"] },
      client: { patch },
    });
    const chips = await screen.findByRole("list", { name: "Selected Groups" });
    expect(chips).toHaveAccessibleDescription(
      "This record has more than 2 groups, so only the first 2 are shown and the field cannot be edited here.",
    );
    expect(screen.queryByRole("combobox", { name: "Groups" })).toBeNull();
    expect(within(chips).queryByRole("button")).toBeNull();
    await userEvent.type(screen.getByLabelText(/Email/), "x");
    await userEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => {
      expect(patch).toHaveBeenCalledWith("/models/users/items/7", { email: "ann@example.comx" });
    });
  });

  it("adds the field on create", async () => {
    const post = vi.fn().mockResolvedValue(row);
    setup("/models/users/new", { meta: withGroups(), client: { post }, responses: choices });
    await userEvent.type(await screen.findByLabelText(/Email/), "new@example.com");
    await userEvent.click(screen.getByRole("combobox", { name: "Groups" }));
    await userEvent.click(await screen.findByRole("option", { name: /Ops/ }));
    await userEvent.click(screen.getByRole("button", { name: "Create user" }));
    await waitFor(() => {
      expect(post).toHaveBeenCalledWith(
        "/models/users/items",
        expect.objectContaining({ email: "new@example.com", groups: [2] }),
      );
    });
  });

  it("lists the links a delete removes in the confirmation", async () => {
    const teams = testModel({
      identity: "teams",
      name: "Team",
      name_plural: "Teams",
      fields: [
        testField({
          name: "members",
          label: "Members",
          type: "many_to_many",
          relation: { target_identity: "users", target_field: "id", value_type: "integer" },
        }),
      ],
    });
    const { get } = setup("/models/users/items/7", {
      meta: withGroups(),
      others: [teams],
      row,
      responses: {
        "/models/users/items/7/links": {
          items: [
            { identity: "users", field: "groups", label: "Groups", count: 1 },
            { identity: "teams", field: "members", label: "Members", count: 3 },
            { identity: "projects", field: "owners", label: "Owners", count: 0 },
          ],
        },
      },
    });
    await userEvent.click(await screen.findByRole("button", { name: "Delete" }));
    const dialog = screen.getByRole("dialog", { name: "Delete User 7?" });
    expect(await within(dialog).findByText("1 link in Groups")).toBeVisible();
    expect(within(dialog).getByText("3 links in Teams › Members")).toBeVisible();
    expect(within(dialog).queryByText(/Owners/)).toBeNull();
    expect(get).toHaveBeenCalledWith("/models/users/items/7/links", expect.anything());
  });

  it("says when the link count could not be loaded", async () => {
    setup("/models/users/items/7", {
      meta: withGroups(),
      row,
      client: {
        get: vi.fn((url: string) =>
          url.endsWith("/links")
            ? Promise.reject(new ApiError(500, "internal_error", "Boom."))
            : url === "/meta"
              ? Promise.resolve({
                  schema_version: "1",
                  version: "0",
                  title: "Admin",
                  show_powered_by: true,
                  max_action_keys: 100,
                  user: { id: "1", username: "admin" },
                  capabilities: { change_password: false, sign_out_everywhere: false },
                  models: [withGroups()],
                })
              : Promise.resolve(row),
        ) as unknown as ApiClient["get"],
      },
    });
    await userEvent.click(await screen.findByRole("button", { name: "Delete" }));
    const dialog = screen.getByRole("dialog", { name: "Delete User 7?" });
    expect(
      await within(dialog).findByText("Could not count the links this delete removes."),
    ).toBeVisible();
  });

  it("asks the server, which knows every affected field, and shows nothing extra for none", async () => {
    const { get } = setup("/models/users/items/7");
    await userEvent.click(await screen.findByRole("button", { name: "Delete" }));
    const dialog = screen.getByRole("dialog", { name: "Delete User 7?" });
    await waitFor(() => {
      expect(get).toHaveBeenCalledWith("/models/users/items/7/links", expect.anything());
    });
    await waitFor(() => {
      expect(dialog).toHaveAccessibleDescription("This cannot be undone.");
    });
    expect(within(dialog).queryByText(/Counting/)).toBeNull();
  });

  it("shows a field whose target model is not registered read-only", async () => {
    const orphan = {
      ...groups,
      relation: { target_identity: null, target_field: "id", value_type: "integer" as const },
    };
    const base = model();
    setup("/models/users/items/7", { meta: { ...base, fields: [...base.fields, orphan] }, row });
    const chips = await screen.findByRole("list", { name: "Selected Groups" });
    expect(within(chips).getByText("Staff")).toBeVisible();
    expect(within(chips).queryByRole("button")).toBeNull();
    expect(screen.queryByRole("combobox", { name: "Groups" })).toBeNull();
  });
});

describe("composite keys (ADR-0020)", () => {
  const members = model({
    pk_field: "id",
    pk_fields: ["id", "email"],
  });
  const key = "7,a%2Fb%2Cc%25"; // (7, "a/b,c%"): the escapes are text in the key
  const member: Row = { ...ROW, pk: key, data: { ...ROW.data, email: "a/b,c%" } };

  it("opens the record whose key holds escapes, named part by part", async () => {
    const { get } = setup(recordPath(key), {
      meta: members,
      row: member,
      responses: { [`/models/users/items/${encodeURIComponent(key)}`]: member },
    });
    const id = members.fields.find((f) => f.name === "id")?.label ?? "id";
    const email = members.fields.find((f) => f.name === "email")?.label ?? "email";
    expect(
      await screen.findByRole("heading", { name: `${members.name} (${id}: 7, ${email}: a/b,c%)` }),
    ).toBeInTheDocument();
    expect(get.mock.calls.map(([url]) => url)).toContain(
      `/models/users/items/${encodeURIComponent(key)}`,
    );
  });

  it("opens a single key that is the text %2F", async () => {
    const odd: Row = { ...ROW, pk: "%2F" };
    setup(recordPath("%2F"), {
      row: odd,
      responses: { "/models/users/items/%252F": odd },
    });
    expect(await screen.findByRole("heading", { name: "User %2F" })).toBeInTheDocument();
  });
});

it("treats a path with a broken escape as not found, never as another key", async () => {
  // "%2F%" cannot be decoded; the router's param would be "/%".
  const { get } = setup("/models/users/items/%252F%25%2", {
    responses: { "/models/users/items/%2F%25": ROW },
  });
  expect(await screen.findByRole("heading", { name: /not found/i })).toBeInTheDocument();
  expect(get.mock.calls.map(([url]) => url)).not.toContain("/models/users/items/%2F%25");
});

function recordPath(pk: string): string {
  return `/models/users/items/${encodeURIComponent(pk)}`;
}
