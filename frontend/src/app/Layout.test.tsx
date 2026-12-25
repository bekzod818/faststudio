import { QueryClient } from "@tanstack/react-query";
import { act, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { RouteObject } from "react-router-dom";

import { queryKeys } from "@/api/hooks";
import { Layout } from "@/app/Layout";
import { fakeClient, renderRoutes } from "@/test/render";

/** Makes the layout's `navigate()` reject, to drive the sign-out failure path. */
const failing = vi.hoisted(() => ({ navigate: false }));

vi.mock("react-router-dom", async (importOriginal) => {
  const actual = await importOriginal<typeof import("react-router-dom")>();
  return {
    ...actual,
    useNavigate: () => {
      const navigate = actual.useNavigate();
      return failing.navigate ? () => Promise.reject(new Error("navigation failed")) : navigate;
    },
  };
});

const ME = { user: { id: "1", username: "admin" } };
const META = {
  schema_version: "1",
  version: "0",
  title: "Test Admin",
  show_powered_by: true,
  max_action_keys: 100,
  user: ME.user,
  models: [],
  capabilities: { change_password: false, sign_out_everywhere: false },
};

function client() {
  return fakeClient({
    get: vi.fn().mockImplementation((path: string) => {
      if (path === "/auth/me") return Promise.resolve(ME);
      if (path === "/meta") return Promise.resolve(META);
      return Promise.reject(new Error(`unexpected GET ${path}`));
    }),
    post: vi.fn().mockResolvedValue(undefined),
  });
}

/** The login route loads lazily (as in App.tsx); `open()` lets its chunk arrive. */
function lazyLogin() {
  let open: () => void = () => undefined;
  const arrived = new Promise<void>((resolve) => {
    open = resolve;
  });
  const route: RouteObject = {
    path: "/login",
    lazy: async () => {
      await arrived;
      return { Component: () => <p>login page</p> };
    },
  };
  return { route, open };
}

function routes(login: RouteObject): RouteObject[] {
  return [
    login,
    {
      element: <Layout />,
      children: [
        { index: true, element: <p>home page</p> },
        { path: "other", element: <p>other page</p> },
      ],
    },
  ];
}

afterEach(() => {
  failing.navigate = false;
  vi.restoreAllMocks();
});

describe("Layout sign-out", () => {
  it("hides the session at once and still reaches login when another navigation interrupts", async () => {
    const login = lazyLogin();
    const { router, queryClient } = renderRoutes(routes(login.route), { client: client() });
    await userEvent.click(await screen.findByRole("button", { name: "Sign out" }));
    // The sign-out navigation waits for the login chunk...
    await waitFor(() => {
      expect(router.state.navigation.state).toBe("loading");
    });
    // ...nothing of the ended session is on screen meanwhile...
    expect(screen.queryByText("home page")).toBeNull();
    expect(screen.queryByRole("button", { name: "Sign out" })).toBeNull();
    expect(screen.getByRole("status")).toBeVisible();
    // ...and a navigation that replaces it (a back button, a stale link) is
    // followed by another sign-out navigation, not by the session's pages.
    await act(() => router.navigate("/other"));
    expect(router.state.location.pathname).toBe("/other"); // the sign-out was interrupted
    expect(screen.queryByText("other page")).toBeNull();
    login.open();
    expect(await screen.findByText("login page")).toBeVisible();
    expect(router.state.location.pathname).toBe("/login");
    // The layout is gone, so its cache was dropped.
    expect(queryClient.getQueryData(queryKeys.me)).toBeUndefined();
  });

  it("drops the cache at once when the sign-out navigation fails", async () => {
    failing.navigate = true;
    const removeQueries = vi.spyOn(QueryClient.prototype, "removeQueries");
    renderRoutes(routes(lazyLogin().route), { client: client() });
    await userEvent.click(await screen.findByRole("button", { name: "Sign out" }));
    // The layout stays (the navigation failed), so it must not keep the data.
    await waitFor(() => {
      expect(removeQueries).toHaveBeenCalled();
    });
    expect(screen.queryByText("home page")).toBeNull();
    expect(screen.getByRole("status")).toBeVisible();
  });
});
