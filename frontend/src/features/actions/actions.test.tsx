import { act as flush, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { ApiError, type ApiClient } from "@/api/client";
import type { ActionMeta, ListResponse, MetaResponse, ModelMeta, Row } from "@/api/contract.gen";
import { Toaster } from "@/components/ui/toaster";
import { ModelListRoute } from "@/features/list/ListPage";
import { RecordRoute } from "@/features/record/RecordPages";
import { getToasts, toast } from "@/lib/toast";
import { translatorFor } from "@/i18n/translate";
import { testModel } from "@/test/fixtures";
import { fakeClient, renderRoutes } from "@/test/render";

import { bulkActions, countText, needsConfirmation, rowActions } from "./actions";

function act(overrides: Partial<ActionMeta> & Pick<ActionMeta, "name">): ActionMeta {
  return {
    label: overrides.name,
    placement: "both",
    confirm: null,
    destructive: false,
    ...overrides,
  };
}

const ACTIVATE = act({ name: "activate", label: "Activate" });
const ARCHIVE = act({ name: "archive", label: "Archive", placement: "row" });
const DELETE_SELECTED = act({
  name: "delete_selected",
  label: "Delete selected",
  placement: "bulk",
  destructive: true,
  confirm: "Delete the selected records? This cannot be undone.",
});
const PURGE = act({ name: "purge", label: "Purge", destructive: true });

function row(id: number, email = `user${String(id)}@example.com`): Row {
  return {
    pk: String(id),
    data: { id, email, is_active: true, status: "TODO", team_id: null },
    labels: {},
    many_labels: {},
    truncated: [],
  };
}

const routes = [
  { path: "/models/:identity", element: <ModelListRoute /> },
  { path: "/models/:identity/items/:pk", element: <RecordRoute /> },
];

function setup(
  path: string,
  {
    actions = [ACTIVATE, ARCHIVE, DELETE_SELECTED],
    maxActionKeys = 100,
    items = [row(1), row(2)],
    post = vi.fn().mockResolvedValue({ count: 2, message: null }),
    record = () => row(1),
  }: {
    actions?: ActionMeta[];
    maxActionKeys?: number;
    items?: Row[];
    post?: ReturnType<typeof vi.fn>;
    record?: () => Row | Promise<Row>;
  } = {},
) {
  const model: ModelMeta = testModel({ actions });
  const meta: MetaResponse = {
    schema_version: "1",
    version: "0",
    title: "Admin",
    show_powered_by: true,
    max_action_keys: maxActionKeys,
    max_export_rows: 10_000,
    user: { id: "99", username: "admin" },
    capabilities: { change_password: false, sign_out_everywhere: false },
    models: [model],
  };
  const get = vi.fn((url: string, options?: { params?: Record<string, unknown> }) => {
    if (url === "/meta") return Promise.resolve(meta);
    if (url === "/models/users/items") {
      const page = Number(options?.params?.page ?? 1);
      const list: ListResponse = {
        items: page === 1 ? items : [row(9)],
        total: items.length + 1,
        page,
        page_size: 2,
      };
      return Promise.resolve(list);
    }
    if (url.startsWith("/models/users/items/")) return Promise.resolve().then(record);
    return Promise.reject(new ApiError(404, "not_found", "Not found."));
  });
  const client = fakeClient({
    get: get as unknown as ApiClient["get"],
    post: post as unknown as ApiClient["post"],
  });
  const listCalls = () => get.mock.calls.filter(([url]) => url === "/models/users/items").length;
  return { ...renderRoutes(routes, { client, path }), get, post, listCalls };
}

afterEach(() => {
  toast.clear();
});

describe("action helpers", () => {
  it("splits actions by placement and ignores unknown placements", () => {
    const odd = { ...ACTIVATE, name: "odd", placement: "toolbar" } as unknown as ActionMeta;
    const model = testModel({ actions: [ACTIVATE, ARCHIVE, DELETE_SELECTED, odd] });
    expect(bulkActions(model).map((a) => a.name)).toEqual(["activate", "delete_selected"]);
    expect(rowActions(model).map((a) => a.name)).toEqual(["activate", "archive"]);
  });

  it("always confirms destructive actions, others only when asked", () => {
    expect(needsConfirmation(ACTIVATE)).toBe(false);
    expect(needsConfirmation({ ...ACTIVATE, confirm: "Sure?" })).toBe(true);
    expect(needsConfirmation(PURGE)).toBe(true);
  });

  it("counts records in the model's own words", () => {
    const model = testModel();
    expect(countText(1, model)).toBe("1 user");
    expect(countText(3, model)).toBe("3 users");
  });

  it("uses the host's plural for Russian counts in the `one` category", () => {
    const ru = translatorFor("ru");
    const model = { ...testModel(), name: "Заметка", name_plural: "Заметки" };
    expect(countText(1, model, ru)).toBe("заметки: 1");
    expect(countText(21, model, ru)).toBe("заметки: 21");
    expect(countText(5, model, ru)).toBe("заметки: 5");
  });
});

describe("list selection", () => {
  it("has no selection or menu when the model has no bulk action", async () => {
    setup("/models/users", { actions: [ARCHIVE] });
    await screen.findByText("user1@example.com");
    expect(screen.queryByRole("checkbox")).toBeNull();
    expect(screen.queryByRole("toolbar", { name: "Actions" })).toBeNull();
  });

  it("offers only bulk actions in the menu", async () => {
    setup("/models/users");
    const menu = await screen.findByRole("combobox", { name: "Action" });
    expect(
      within(menu)
        .getAllByRole("option")
        .map((o) => o.textContent),
    ).toEqual(["Choose an action…", "Activate", "Delete selected"]);
    expect(screen.getByRole("button", { name: "Run" })).toBeDisabled();
  });

  it("runs an action on the selected rows and clears the selection", async () => {
    const post = vi.fn().mockResolvedValue({ count: 1, message: "1 user activated." });
    const { listCalls } = setup("/models/users", { post });
    await userEvent.click(await screen.findByRole("checkbox", { name: "Select user 2" }));
    expect(screen.getByText("1 user selected")).toBeVisible();
    await userEvent.selectOptions(screen.getByRole("combobox", { name: "Action" }), "Activate");
    const before = listCalls();
    await userEvent.click(screen.getByRole("button", { name: "Run" }));
    await waitFor(() => {
      expect(post).toHaveBeenCalledWith("/models/users/actions/activate", { pks: ["2"] });
    });
    expect(screen.queryByRole("dialog")).toBeNull(); // no confirmation asked
    await waitFor(() => {
      expect(getToasts().map((t) => t.message)).toContain("1 user activated.");
    });
    expect(screen.getByRole("checkbox", { name: "Select user 2" })).not.toBeChecked();
    await waitFor(() => {
      expect(listCalls()).toBeGreaterThan(before); // the list is refreshed
    });
  });

  it("sends the selected keys in page order", async () => {
    const { post } = setup("/models/users");
    await userEvent.click(await screen.findByRole("checkbox", { name: "Select user 2" }));
    await userEvent.click(screen.getByRole("checkbox", { name: "Select user 1" }));
    await userEvent.selectOptions(screen.getByRole("combobox", { name: "Action" }), "Activate");
    await userEvent.click(screen.getByRole("button", { name: "Run" }));
    await waitFor(() => {
      expect(post).toHaveBeenCalledWith("/models/users/actions/activate", { pks: ["1", "2"] });
    });
    // No message from the action: a neutral summary.
    await waitFor(() => {
      expect(getToasts().map((t) => t.message)).toContain("Activate: 2 users.");
    });
  });

  it("selects the whole page, then clears it", async () => {
    setup("/models/users");
    const all = await screen.findByRole("checkbox", { name: "Select users on this page" });
    await userEvent.click(all);
    expect(screen.getByRole("checkbox", { name: "Select user 1" })).toBeChecked();
    expect(screen.getByRole("checkbox", { name: "Select user 2" })).toBeChecked();
    expect(all).toBeChecked();
    await userEvent.click(screen.getByRole("button", { name: "Clear selection" }));
    expect(screen.getByRole("checkbox", { name: "Select user 1" })).not.toBeChecked();
    expect(all).not.toBeChecked();
  });

  it("marks a partial page selection as indeterminate", async () => {
    setup("/models/users");
    await userEvent.click(await screen.findByRole("checkbox", { name: "Select user 1" }));
    const all = screen.getByRole("checkbox", { name: "Select users on this page" });
    expect((all as HTMLInputElement).indeterminate).toBe(true);
    await userEvent.click(all); // a partial selection is cleared
    expect(screen.getByRole("checkbox", { name: "Select user 1" })).not.toBeChecked();
  });

  it("never selects more than max_action_keys rows", async () => {
    setup("/models/users", { maxActionKeys: 1 });
    await userEvent.click(
      await screen.findByRole("checkbox", { name: "Select the first 1 users on this page" }),
    );
    expect(screen.getByRole("checkbox", { name: "Select user 1" })).toBeChecked();
    expect(screen.getByRole("checkbox", { name: "Select user 2" })).not.toBeChecked();
    expect(screen.getByRole("checkbox", { name: "Select user 2" })).toBeDisabled();
    expect(screen.getByText(/at most 1 at once/)).toBeVisible();
  });

  it("starts a new selection on another page", async () => {
    setup("/models/users");
    await userEvent.click(await screen.findByRole("checkbox", { name: "Select user 1" }));
    await userEvent.click(screen.getByRole("button", { name: /next/i }));
    expect(await screen.findByRole("checkbox", { name: "Select user 9" })).not.toBeChecked();
    expect(screen.getByText("Select rows to run an action.")).toBeVisible();
    await userEvent.click(screen.getByRole("button", { name: /previous/i }));
    expect(await screen.findByRole("checkbox", { name: "Select user 1" })).not.toBeChecked();
  });

  it("starts a new selection after a search", async () => {
    setup("/models/users");
    await userEvent.click(await screen.findByRole("checkbox", { name: "Select user 1" }));
    await userEvent.type(screen.getByRole("searchbox"), "user");
    await waitFor(
      () => {
        expect(screen.getByText("Select rows to run an action.")).toBeVisible();
      },
      { timeout: 2000 },
    );
    expect(await screen.findByRole("checkbox", { name: "Select user 1" })).not.toBeChecked();
  });

  it("sends one request for a double click", async () => {
    const { post } = setup("/models/users");
    await userEvent.click(await screen.findByRole("checkbox", { name: "Select user 1" }));
    await userEvent.selectOptions(screen.getByRole("combobox", { name: "Action" }), "Activate");
    // Two clicks in the same tick, before any re-render can disable the button.
    const run = screen.getByRole("button", { name: "Run" });
    fireEvent.click(run);
    fireEvent.click(run);
    await waitFor(() => {
      expect(getToasts().length).toBeGreaterThan(0);
    });
    expect(post).toHaveBeenCalledTimes(1);
  });

  it("confirms destructive actions and can be cancelled", async () => {
    const { post } = setup("/models/users");
    await userEvent.click(await screen.findByRole("checkbox", { name: "Select user 1" }));
    await userEvent.selectOptions(
      screen.getByRole("combobox", { name: "Action" }),
      "Delete selected",
    );
    await userEvent.click(screen.getByRole("button", { name: "Run" }));
    const dialog = await screen.findByRole("dialog");
    expect(dialog).toHaveTextContent("Delete the selected records? This cannot be undone.");
    await userEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
    expect(post).not.toHaveBeenCalled();
    expect(screen.getByRole("checkbox", { name: "Select user 1" })).toBeChecked();

    await userEvent.click(screen.getByRole("button", { name: "Run" }));
    await userEvent.click(
      within(await screen.findByRole("dialog")).getByRole("button", { name: "Delete selected" }),
    );
    await waitFor(() => {
      expect(post).toHaveBeenCalledWith("/models/users/actions/delete_selected", { pks: ["1"] });
    });
  });

  it("asks before a destructive action even without a confirm text", async () => {
    const { post } = setup("/models/users", { actions: [PURGE] });
    await userEvent.click(await screen.findByRole("checkbox", { name: "Select user 2" }));
    await userEvent.selectOptions(screen.getByRole("combobox", { name: "Action" }), "Purge");
    await userEvent.click(screen.getByRole("button", { name: "Run" }));
    expect(await screen.findByRole("dialog")).toHaveTextContent("Run “Purge” on 1 user?");
    expect(post).not.toHaveBeenCalled();
  });

  it("shows a refusal's message and keeps the selection", async () => {
    const post = vi
      .fn()
      .mockRejectedValue(new ApiError(409, "action_refused", "User 2 is locked."));
    setup("/models/users", { post });
    await userEvent.click(await screen.findByRole("checkbox", { name: "Select user 2" }));
    await userEvent.selectOptions(screen.getByRole("combobox", { name: "Action" }), "Activate");
    await userEvent.click(screen.getByRole("button", { name: "Run" }));
    await waitFor(() => {
      expect(getToasts()).toContainEqual(
        expect.objectContaining({ variant: "error", message: "User 2 is locked." }),
      );
    });
    expect(screen.getByRole("checkbox", { name: "Select user 2" })).toBeChecked();
  });
});

describe("protected accounts in the list (ADR-0031 §2)", () => {
  const guarded = (pk: number): Row => ({ ...row(pk), account_protected: true });

  it("offers no selection for protected rows and marks them", async () => {
    setup("/models/users", { items: [guarded(1), row(2)] });
    await screen.findByText("user1@example.com");
    expect(screen.queryByRole("checkbox", { name: "Select user 1" })).toBeNull();
    expect(screen.getByRole("checkbox", { name: "Select user 2" })).toBeEnabled();
    const first = screen.getByText("user1@example.com").closest("tr");
    expect(first).not.toBeNull();
    expect(within(first as HTMLElement).getByText("Protected account")).toBeVisible();
    const second = screen.getByText("user2@example.com").closest("tr");
    expect(within(second as HTMLElement).queryByText("Protected account")).toBeNull();
  });

  it("selects only the unprotected rows of the page and never sends a protected key", async () => {
    const { post } = setup("/models/users", { items: [guarded(1), row(2)] });
    const all = await screen.findByRole("checkbox", { name: "Select users on this page" });
    await userEvent.click(all);
    expect(all).toBeChecked();
    expect(screen.getByText("1 user selected")).toBeVisible();
    await userEvent.selectOptions(screen.getByRole("combobox", { name: "Action" }), "Activate");
    await userEvent.click(screen.getByRole("button", { name: "Run" }));
    await waitFor(() => {
      expect(post).toHaveBeenCalledWith("/models/users/actions/activate", { pks: ["2"] });
    });
  });

  it("disables page selection when every row is protected", async () => {
    setup("/models/users", { items: [guarded(1), guarded(2)] });
    expect(
      await screen.findByRole("checkbox", { name: "Select users on this page" }),
    ).toBeDisabled();
    expect(screen.getAllByText("Protected account")).toHaveLength(2);
  });

  it("shows the server's refusal of delete_selected as a whole", async () => {
    const message = "This account is protected and cannot be changed here.";
    const post = vi.fn().mockRejectedValue(new ApiError(409, "protected_account", message));
    // A stale page: user 2 became protected after the list loaded.
    setup("/models/users", { post });
    await userEvent.click(await screen.findByRole("checkbox", { name: "Select user 2" }));
    await userEvent.selectOptions(
      screen.getByRole("combobox", { name: "Action" }),
      "Delete selected",
    );
    await userEvent.click(screen.getByRole("button", { name: "Run" }));
    await userEvent.click(
      within(await screen.findByRole("dialog")).getByRole("button", { name: "Delete selected" }),
    );
    await waitFor(() => {
      expect(getToasts()).toContainEqual(expect.objectContaining({ variant: "error", message }));
    });
  });
});

describe("row actions", () => {
  it("shows row and both actions on the record page, not bulk ones", async () => {
    setup("/models/users/items/1");
    const bar = await screen.findByRole("toolbar", { name: "Actions" });
    expect(
      within(bar)
        .getAllByRole("button")
        .map((b) => b.textContent),
    ).toEqual(["Activate", "Archive"]);
  });

  it("has no toolbar without row actions", async () => {
    setup("/models/users/items/1", { actions: [DELETE_SELECTED] });
    await screen.findByLabelText(/Email/);
    expect(screen.queryByRole("toolbar", { name: "Actions" })).toBeNull();
  });

  it("runs on the record and shows the refreshed record", async () => {
    let email = "before@example.com";
    const post = vi.fn(() => {
      email = "after@example.com";
      return Promise.resolve({ count: 1, message: "Archived." });
    });
    setup("/models/users/items/1", { post, record: () => row(1, email) });
    expect(await screen.findByLabelText(/Email/)).toHaveValue("before@example.com");
    await userEvent.click(screen.getByRole("button", { name: "Archive" }));
    await waitFor(() => {
      expect(post).toHaveBeenCalledWith("/models/users/actions/archive", { pks: ["1"] });
    });
    await waitFor(() => {
      expect(screen.getByLabelText(/Email/)).toHaveValue("after@example.com");
    });
    expect(getToasts().map((t) => t.message)).toContain("Archived.");
  });

  it("restarts the form from the record as refetched after the action", async () => {
    // A save lands between the click and the action's answer, and the refetch
    // answers late: the form must end on the refetched record.
    let answer: (value: unknown) => void = () => undefined;
    let release: (row: Row) => void = () => undefined;
    let refetching = false;
    const post = vi.fn(
      () =>
        new Promise((resolve) => {
          answer = resolve;
        }),
    );
    const { queryClient } = setup("/models/users/items/1", {
      post,
      record: () =>
        refetching
          ? new Promise<Row>((resolve) => {
              release = resolve;
            })
          : row(1, "before@example.com"),
    });
    expect(await screen.findByLabelText(/Email/)).toHaveValue("before@example.com");
    await userEvent.click(screen.getByRole("button", { name: "Archive" }));
    await flush(async () => {
      queryClient.setQueryData(["item", "users", "1"], row(1, "saved@example.com"));
      refetching = true;
      answer({ count: 1, message: null });
      await new Promise((resolve) => setTimeout(resolve, 50));
    });
    await flush(async () => {
      release(row(1, "after@example.com"));
      await new Promise((resolve) => setTimeout(resolve, 50));
    });
    await waitFor(() => {
      expect(screen.getByLabelText(/Email/)).toHaveValue("after@example.com");
    });
  });

  it("shows not found when the action deleted the record", async () => {
    let gone = false;
    const post = vi.fn(() => {
      gone = true;
      return Promise.resolve({ count: 1, message: "Gone." });
    });
    setup("/models/users/items/1", {
      post,
      record: () => {
        if (gone) throw new ApiError(404, "not_found", "Not found.");
        return row(1);
      },
    });
    await userEvent.click(await screen.findByRole("button", { name: "Archive" }));
    expect(await screen.findByRole("heading", { name: "Page not found" })).toBeVisible();
  });

  it("warns that unsaved changes will be lost", async () => {
    const { post } = setup("/models/users/items/1");
    const email = await screen.findByLabelText(/Email/);
    await userEvent.type(email, "x");
    await userEvent.click(screen.getByRole("button", { name: "Archive" }));
    const dialog = await screen.findByRole("dialog");
    expect(dialog).toHaveTextContent("Your unsaved changes on this page will be lost.");
    await userEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
    expect(post).not.toHaveBeenCalled();
    expect(email).toHaveValue("user1@example.comx");
  });
});

describe("messages", () => {
  it("renders an action's message as text, never as HTML", async () => {
    render(<Toaster />);
    toast.success('<img src="x" onerror="alert(1)"> **done**');
    expect(await screen.findByText('<img src="x" onerror="alert(1)"> **done**')).toBeVisible();
    expect(document.querySelector("img")).toBeNull();
    expect(document.querySelector("strong")).toBeNull();
  });
});
