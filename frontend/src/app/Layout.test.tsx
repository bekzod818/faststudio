import { QueryClient } from "@tanstack/react-query";
import { act, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useEffect, useState } from "react";
import type { RouteObject } from "react-router-dom";

import { queryKeys } from "@/api/hooks";
import { Layout } from "@/app/Layout";
import { PageHeading } from "@/app/PageHeading";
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

/** A page whose heading appears a moment after it renders (a page still loading). */
function LatePage() {
  const [shown, setShown] = useState(false);
  useEffect(() => {
    const timer = setTimeout(() => {
      setShown(true);
    }, 20);
    return () => {
      clearTimeout(timer);
    };
  }, []);
  return shown ? <PageHeading>Late</PageHeading> : <p role="status">loading</p>;
}

function pageRoutes(): RouteObject[] {
  return [
    {
      element: <Layout />,
      children: [
        { index: true, element: <PageHeading>Home</PageHeading> },
        {
          path: "other",
          element: (
            <>
              <PageHeading>Other</PageHeading>
              <button type="button">in page</button>
            </>
          ),
        },
        { path: "late", element: <LatePage /> },
      ],
    },
  ];
}

describe("Layout skip link (#157)", () => {
  it("is the first focusable element and moves focus to main", async () => {
    renderRoutes(pageRoutes(), { client: client() });
    await screen.findByRole("heading", { name: "Home" });
    await userEvent.tab();
    const skip = screen.getByRole("link", { name: "Skip to main content" });
    expect(skip).toHaveFocus();
    expect(skip).toHaveAttribute("href", "#fs-main");
    await userEvent.keyboard("{Enter}");
    const main = screen.getByRole("main");
    expect(main).toHaveFocus();
    expect(main).toHaveAttribute("id", "fs-main");
    expect(main).toHaveAttribute("tabindex", "-1");
  });

  it("does not change the route", async () => {
    const { router } = renderRoutes(pageRoutes(), { client: client(), path: "/other" });
    await userEvent.click(await screen.findByRole("link", { name: "Skip to main content" }));
    expect(router.state.location.pathname).toBe("/other");
    expect(router.state.location.hash).toBe("");
  });
});

describe("Layout focus after navigation (#156)", () => {
  it("leaves focus alone on the first page", async () => {
    renderRoutes(pageRoutes(), { client: client() });
    expect(await screen.findByRole("heading", { name: "Home" })).not.toHaveFocus();
    expect(document.activeElement).toBe(document.body);
  });

  it("moves focus to the new page's h1", async () => {
    const { router } = renderRoutes(pageRoutes(), { client: client() });
    await screen.findByRole("heading", { name: "Home" });
    await act(() => router.navigate("/other"));
    expect(screen.getByRole("heading", { level: 1, name: "Other" })).toHaveFocus();
  });

  it("keeps focus when only the query string changes", async () => {
    const { router } = renderRoutes(pageRoutes(), { client: client(), path: "/other" });
    const button = await screen.findByRole("button", { name: "in page" });
    button.focus();
    await act(() => router.navigate("/other?q=x&page=2"));
    expect(button).toHaveFocus();
  });

  it("does not take focus back when the admin moved on before the heading appeared", async () => {
    const { router } = renderRoutes(pageRoutes(), { client: client() });
    await screen.findByRole("heading", { name: "Home" });
    await act(() => router.navigate("/late"));
    expect(screen.getByRole("status")).toHaveTextContent("loading");
    // Tabbed to the header while the page loads: that is where they are now.
    const signOut = screen.getByRole("button", { name: "Sign out" });
    signOut.focus();
    const heading = await screen.findByRole("heading", { level: 1, name: "Late" });
    await act(() => new Promise((resolve) => setTimeout(resolve, 30)));
    expect(heading).not.toHaveFocus();
    expect(signOut).toHaveFocus();
  });

  it("focuses a heading that appears once the page has loaded", async () => {
    const { router } = renderRoutes(pageRoutes(), { client: client() });
    await screen.findByRole("heading", { name: "Home" });
    await act(() => router.navigate("/late"));
    expect(screen.getByRole("status")).toHaveTextContent("loading");
    await waitFor(() => {
      expect(screen.getByRole("heading", { level: 1, name: "Late" })).toHaveFocus();
    });
  });
});
