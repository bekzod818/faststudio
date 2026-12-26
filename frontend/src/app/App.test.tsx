import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "@/api/client";
import { getToasts, toast } from "@/lib/toast";

import { App } from "./App";
import { shouldRetry } from "./query";

const CONFIG = {
  schemaVersion: "1",
  baseUrl: "/admin",
  apiUrl: "/admin/api/v1",
  title: "Test Admin",
  maxListOffset: 10_000,
  locale: "en",
  locales: ["en"],
  titles: {},
  logoUrl: null,
  logoDarkUrl: null,
  loginNotice: {},
} as const;

const ME = { user: { id: "1", username: "admin" } };
function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

const NOT_AUTHENTICATED = { error: { code: "not_authenticated", message: "Sign in." } };

describe("App", () => {
  let routes: Record<string, () => Response | Promise<Response>>;
  /** Paths whose response never arrives; aborting rejects them (logged in `events`). */
  let hanging: Set<string>;
  let events: string[];
  let fetchMock: ReturnType<typeof vi.fn<(input: string, init?: RequestInit) => Promise<Response>>>;

  beforeEach(() => {
    routes = {};
    hanging = new Set();
    events = [];
    fetchMock = vi.fn((input: string, init?: RequestInit) => {
      const path = input.replace(/^\/admin\/api\/v1/u, "");
      events.push(`${init?.method ?? "GET"} ${path}`);
      if (hanging.has(path)) {
        return new Promise<Response>((_resolve, reject) => {
          init?.signal?.addEventListener("abort", () => {
            events.push(`aborted ${path}`);
            reject(new DOMException("aborted", "AbortError"));
          });
        });
      }
      const handler = routes[path];
      return Promise.resolve(
        handler ? handler() : json(404, { error: { code: "not_found", message: "x" } }),
      );
    });
    vi.stubGlobal("fetch", fetchMock);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    toast.clear();
    window.history.replaceState(null, "", "/");
  });

  it("starts in the stored locale before the first request (ADR-0025 §3)", async () => {
    localStorage.setItem("faststudio:locale", "ru");
    routes["/auth/me"] = () => json(401, NOT_AUTHENTICATED);
    window.history.replaceState(null, "", "/admin/");
    render(
      <App
        config={{ ...CONFIG, locales: ["en", "ru"], titles: { en: "Test Admin", ru: "Админка" } }}
      />,
    );
    expect(await screen.findByRole("heading", { name: "Админка" })).toBeVisible();
    expect(document.documentElement.lang).toBe("ru");
    expect(document.title).toBe("Войти · Админка"); // the sign-in page of the admin (#155)
    expect(fetchMock.mock.calls[0]?.[0]).toBe("/admin/api/v1/auth/me");
    const [, init] = fetchMock.mock.calls[0] ?? [];
    expect(new Headers(init?.headers).get("accept-language")).toBe("ru");
    expect(screen.getByRole("combobox")).toHaveValue("ru");
  });

  it("ignores a stored locale the admin does not have", async () => {
    localStorage.setItem("faststudio:locale", "ru");
    routes["/auth/me"] = () => json(401, NOT_AUTHENTICATED);
    window.history.replaceState(null, "", "/admin/");
    render(<App config={CONFIG} />);
    expect(await screen.findByRole("heading", { name: "Test Admin" })).toBeVisible();
    expect(document.documentElement.lang).toBe("en");
    expect(fetchMock.mock.calls[0]?.[0]).toBe("/admin/api/v1/auth/me");
    const [, init] = fetchMock.mock.calls[0] ?? [];
    expect(new Headers(init?.headers).get("accept-language")).toBe("en");
    expect(screen.queryByRole("combobox")).toBeNull();
  });

  it("sends anonymous visitors to login once, without a toast", async () => {
    routes["/auth/me"] = () => json(401, NOT_AUTHENTICATED);
    window.history.replaceState(null, "", "/admin/models/users");
    render(<App config={CONFIG} />);
    expect(await screen.findByRole("heading", { name: "Test Admin" })).toBeVisible();
    expect(window.location.pathname).toBe("/admin/login");
    expect(new URLSearchParams(window.location.search).get("next")).toBe("/models/users");
    expect(fetchMock).toHaveBeenCalledTimes(1); // a 401 is not retried
    expect(screen.queryByText(/session has ended/i)).toBeNull();
  });

  it.each([true, false])(
    "links to the password page only when the backend offers it (%s)",
    async (offered) => {
      routes["/auth/me"] = () => json(200, ME);
      routes["/meta"] = () =>
        json(200, {
          schema_version: "1",
          version: "0",
          title: "Test Admin",
          show_powered_by: true,
          max_action_keys: 100,
          user: ME.user,
          models: [],
          capabilities: { change_password: offered, sign_out_everywhere: false },
        });
      window.history.replaceState(null, "", "/admin/");
      render(<App config={CONFIG} />);
      expect(await screen.findByRole("button", { name: "Sign out" })).toBeVisible();
      await waitFor(() => {
        expect(screen.queryByRole("link", { name: "Change password" }) !== null).toBe(offered);
      });
    },
  );

  const metaWith = (signOutEverywhere: boolean) => () =>
    json(200, {
      schema_version: "1",
      version: "0",
      title: "Test Admin",
      show_powered_by: true,
      max_action_keys: 100,
      user: ME.user,
      models: [],
      capabilities: { change_password: false, sign_out_everywhere: signOutEverywhere },
    });

  it.each([true, false])(
    "offers sign out everywhere only when the backend does (%s)",
    async (offered) => {
      routes["/auth/me"] = () => json(200, ME);
      routes["/meta"] = metaWith(offered);
      window.history.replaceState(null, "", "/admin/");
      render(<App config={CONFIG} />);
      expect(await screen.findByRole("button", { name: "Sign out" })).toBeVisible();
      await waitFor(() => {
        expect(screen.queryByRole("button", { name: "Sign out everywhere" }) !== null).toBe(
          offered,
        );
      });
    },
  );

  it("aborts requests in flight before signing out, and sends nothing until it is done", async () => {
    routes["/auth/me"] = () => json(200, ME);
    // Slower than TanStack's 1 s retry delay: an aborted query must not retry meanwhile.
    routes["/auth/logout"] = () =>
      new Promise((resolve) => {
        setTimeout(() => {
          events.push("logout answered");
          resolve(new Response(null, { status: 204 }));
        }, 1500);
      });
    hanging.add("/meta"); // e.g. a slow read still running when Sign out is clicked
    window.history.replaceState(null, "", "/admin/");
    render(<App config={CONFIG} />);
    await userEvent.click(await screen.findByRole("button", { name: "Sign out" }));
    await waitFor(
      () => {
        expect(window.location.pathname).toBe("/admin/login");
      },
      { timeout: 4000 },
    );
    const logout = events.indexOf("POST /auth/logout");
    expect(logout).toBeGreaterThan(-1);
    expect(events.indexOf("aborted /meta")).toBeGreaterThan(-1);
    expect(events.indexOf("aborted /meta")).toBeLessThan(logout);
    // Nothing is sent while the logout is on its way (it would still carry the
    // old cookie); afterwards the cookie is cleared, so later reads are harmless.
    const answered = events.indexOf("logout answered");
    expect(answered).toBeGreaterThan(logout);
    expect(events.slice(logout + 1, answered).filter((e) => !e.startsWith("aborted"))).toEqual([]);
  }, 10_000);

  it.each([
    ["Sign out", "/auth/logout"],
    ["Sign out everywhere", "/auth/sign-out-everywhere"],
  ])("reads nothing more of the ended session after %s", async (button, path) => {
    // The layout must be gone before the cache is cleared: otherwise its
    // queries (me, meta) fetch again, with no session, and get 401s.
    routes["/auth/me"] = () => json(200, ME);
    routes["/meta"] = metaWith(true);
    routes[path] = () => {
      events.push("session ended");
      return new Response(null, { status: 204 });
    };
    window.history.replaceState(null, "", "/admin/");
    // Whether the signed-in layout was still on screen when the cache was dropped.
    const layoutAtRemoval: boolean[] = [];
    // Called below with the client as `this` (apply), so it is never unbound.
    // eslint-disable-next-line @typescript-eslint/unbound-method
    const original = QueryClient.prototype.removeQueries;
    vi.spyOn(QueryClient.prototype, "removeQueries").mockImplementation(function (
      this: QueryClient,
      ...args: Parameters<QueryClient["removeQueries"]>
    ) {
      layoutAtRemoval.push(screen.queryByRole("button", { name: "Sign out" }) !== null);
      original.apply(this, args);
    });
    render(<App config={CONFIG} />);
    await userEvent.click(await screen.findByRole("button", { name: button }));
    if (button === "Sign out everywhere") {
      await userEvent.click(
        within(await screen.findByRole("dialog", { name: "Sign out everywhere?" })).getByRole(
          "button",
          { name: "Sign out everywhere" },
        ),
      );
    }
    await waitFor(() => {
      expect(window.location.pathname).toBe("/admin/login");
    });
    expect(await screen.findByRole("button", { name: "Sign in" })).toBeVisible();
    // Give any refetch a chance to start before checking.
    await new Promise((resolve) => setTimeout(resolve, 50));
    const ended = events.indexOf("session ended");
    expect(ended).toBeGreaterThan(-1);
    expect(events.slice(ended + 1).filter((e) => !e.startsWith("aborted"))).toEqual([]);
    // The cache is dropped once, after the layout is gone (never while its
    // queries can still render and fetch again).
    expect(layoutAtRemoval).toEqual([false]);
  });

  it("signs out everywhere after confirmation", async () => {
    routes["/auth/me"] = () => json(200, ME);
    routes["/meta"] = metaWith(true);
    routes["/auth/sign-out-everywhere"] = () => new Response(null, { status: 204 });
    window.history.replaceState(null, "", "/admin/");
    render(<App config={CONFIG} />);
    await userEvent.click(await screen.findByRole("button", { name: "Sign out everywhere" }));
    const dialog = await screen.findByRole("dialog", { name: "Sign out everywhere?" });
    expect(dialog).toHaveTextContent(/every browser and on every device/u);
    const posted = () =>
      fetchMock.mock.calls.filter(([url]) => url.endsWith("/auth/sign-out-everywhere"));
    // Cancelling sends nothing.
    await userEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
    expect(posted()).toHaveLength(0);
    await userEvent.click(screen.getByRole("button", { name: "Sign out everywhere" }));
    await userEvent.click(
      within(await screen.findByRole("dialog", { name: "Sign out everywhere?" })).getByRole(
        "button",
        { name: "Sign out everywhere" },
      ),
    );
    await waitFor(() => {
      expect(window.location.pathname).toBe("/admin/login");
    });
    expect(posted()).toHaveLength(1);
    expect((posted()[0]?.[1] as RequestInit).method).toBe("POST");
    expect(getToasts().map((t) => t.message)).toContain("Signed out on every device.");
  });

  it("shows the server's refusal of sign out everywhere (409 protected_account)", async () => {
    // A stale page: the capability was offered, then the account became protected.
    routes["/auth/me"] = () => json(200, ME);
    routes["/meta"] = metaWith(true);
    const message = "This account is protected and cannot be changed here.";
    routes["/auth/sign-out-everywhere"] = () =>
      json(409, { error: { code: "protected_account", message, details: null } });
    window.history.replaceState(null, "", "/admin/");
    render(<App config={CONFIG} />);
    await userEvent.click(await screen.findByRole("button", { name: "Sign out everywhere" }));
    await userEvent.click(
      within(await screen.findByRole("dialog", { name: "Sign out everywhere?" })).getByRole(
        "button",
        { name: "Sign out everywhere" },
      ),
    );
    await waitFor(() => {
      expect(getToasts()).toContainEqual(expect.objectContaining({ variant: "error", message }));
    });
    expect(window.location.pathname).toBe("/admin/");
    expect(screen.getByRole("button", { name: "Sign out" })).toBeVisible();
  });

  it("returns an expired session to login with the in-app path", async () => {
    routes["/auth/me"] = () => json(200, ME);
    routes["/meta"] = () => json(401, NOT_AUTHENTICATED);
    window.history.replaceState(null, "", "/admin/models/users");
    render(<App config={CONFIG} />);
    expect(await screen.findByText(/session has ended/i)).toBeVisible();
    await waitFor(() => {
      expect(window.location.pathname).toBe("/admin/login");
    });
    expect(new URLSearchParams(window.location.search).get("next")).toBe("/models/users");
  });
});

describe("shouldRetry", () => {
  it("never retries client errors", () => {
    expect(shouldRetry(0, new ApiError(404, "not_found", "x"))).toBe(false);
  });

  it("retries other failures once", () => {
    const network = new ApiError(0, "network_error", "x");
    expect(shouldRetry(0, network)).toBe(true);
    expect(shouldRetry(1, network)).toBe(false);
  });
});
