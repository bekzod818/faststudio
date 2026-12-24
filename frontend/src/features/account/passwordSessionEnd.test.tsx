// ADR-0030 §2 (H3): a password change answering 204 may have renewed the
// session or ended it (the session store failed after the commit). The next
// request tells which; a 401 there sends the admin to sign in with a notice.
import { QueryClient } from "@tanstack/react-query";
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { createApiClient } from "@/api/client";
import type { MetaResponse } from "@/api/contract.gen";
import { queryKeys } from "@/api/hooks";
import { clearPasswordChanged, createUnauthorizedHandler } from "@/app/session";
import { getToasts, toast } from "@/lib/toast";
import { renderRoutes } from "@/test/render";

import { ChangePasswordPage } from "./ChangePasswordPage";

const ME = { user: { id: "1", username: "admin" } };
const NOT_AUTHENTICATED = { error: { code: "not_authenticated", message: "Sign in." } };
const META: MetaResponse = {
  schema_version: "1",
  version: "0",
  title: "Admin",
  show_powered_by: true,
  max_action_keys: 100,
  max_export_rows: 10_000,
  user: ME.user,
  models: [],
  capabilities: { change_password: true, sign_out_everywhere: false },
};
const CHANGED = "Your password was changed. Please sign in with your new password.";
const ENDED = "Your session has ended. Please sign in again.";

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

/** The real API client and 401 handler, as App wires them; `/auth/me` per test. */
function setup(me: () => Response) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  queryClient.setQueryData(queryKeys.me, ME);
  const holder: { router?: ReturnType<typeof renderRoutes>["router"] } = {};
  const fetchMock = vi.fn((input: string) => {
    if (input === "/api/meta") return Promise.resolve(json(200, META));
    if (input === "/api/auth/password") return Promise.resolve(new Response(null, { status: 204 }));
    if (input === "/api/auth/me") return Promise.resolve(me());
    return Promise.resolve(json(404, { error: { code: "not_found", message: "Not found." } }));
  });
  const client = createApiClient({
    apiUrl: "/api",
    fetch: fetchMock as unknown as typeof fetch,
    onUnauthorized: createUnauthorizedHandler({
      queryClient,
      basename: "/",
      router: () => {
        if (holder.router === undefined) throw new Error("router not ready");
        return holder.router;
      },
    }),
  });
  const result = renderRoutes(
    [
      { path: "/", element: <p>Dashboard</p> },
      { path: "/login", element: <p>Sign-in page</p> },
      { path: "/account/password", element: <ChangePasswordPage /> },
    ],
    { client, queryClient, path: "/account/password" },
  );
  holder.router = result.router;
  return { ...result, client };
}

async function changePassword() {
  await screen.findByRole("heading", { name: "Change password" });
  await userEvent.type(screen.getByLabelText("Current password"), "old one");
  await userEvent.type(screen.getByLabelText("New password"), "a new passphrase");
  await userEvent.type(screen.getByLabelText("Confirm new password"), "a new passphrase");
  await userEvent.click(screen.getByRole("button", { name: "Change password" }));
}

afterEach(() => {
  toast.clear();
  clearPasswordChanged();
});

describe("a password change that ended the session", () => {
  it("sends the admin to sign in with a notice when the next request is refused", async () => {
    const { router, queryClient } = setup(() => json(401, NOT_AUTHENTICATED));
    await changePassword();
    await waitFor(() => {
      expect(router.state.location.pathname).toBe("/login");
    });
    expect(await screen.findByText("Sign-in page")).toBeVisible();
    expect(getToasts().map((t) => t.message)).toEqual([CHANGED]);
    expect(queryClient.getQueryData(queryKeys.me)).toBeUndefined();
  });

  it("goes to the dashboard when the session was renewed, and forgets the change", async () => {
    let meStatus = 200;
    const { router, client } = setup(() =>
      meStatus === 200 ? json(200, ME) : json(401, NOT_AUTHENTICATED),
    );
    await changePassword();
    await waitFor(() => {
      expect(router.state.location.pathname).toBe("/");
    });
    expect(getToasts().map((t) => t.message)).toEqual([
      "Password changed. Other sessions were signed out.",
    ]);
    // A later, unrelated 401 (e.g. the idle timeout) is a plain session end.
    toast.clear();
    meStatus = 401;
    await client.get("/auth/me").catch(() => undefined);
    expect(getToasts().map((t) => t.message)).toEqual([ENDED]);
  });

  it.each([
    ["a server error", () => json(500, { error: { code: "internal_error", message: "Oops." } })],
    [
      "a network failure",
      () => {
        throw new TypeError("Failed to fetch");
      },
    ],
  ])("reports the change when the check fails with %s", async (_name, me) => {
    const { router } = setup(me);
    await changePassword();
    await waitFor(() => {
      expect(router.state.location.pathname).toBe("/");
    });
    expect(getToasts().map((t) => t.message)).toEqual([
      "Password changed. Other sessions were signed out.",
    ]);
  });
});
