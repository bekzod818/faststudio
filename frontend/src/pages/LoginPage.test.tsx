import { QueryClient } from "@tanstack/react-query";
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { ApiError } from "@/api/client";
import { queryKeys } from "@/api/hooks";
import { LoginPage } from "./LoginPage";
import { ru } from "@/i18n/ru";
import { DEV_CONFIG } from "@/lib/config";
import { fakeClient, renderRoutes } from "@/test/render";

const routes = [
  { path: "/login", element: <LoginPage /> },
  { path: "/", element: <p>home</p> },
  { path: "/models/users", element: <p>users page</p> },
];

describe("LoginPage", () => {
  it("is titled as the sign-in page of the admin (#155)", async () => {
    renderRoutes(routes, {
      client: fakeClient(),
      path: "/login",
      config: { ...DEV_CONFIG, locales: ["en", "ru"], titles: { en: "Shop", ru: "Магазин" } },
    });
    expect(document.title).toBe("Sign in · Shop");
    await userEvent.selectOptions(screen.getByRole("combobox"), "ru");
    expect(document.title).toBe("Войти · Магазин");
  });

  it("validates before submitting", async () => {
    const post = vi.fn();
    renderRoutes(routes, { client: fakeClient({ post }), path: "/login" });
    await userEvent.click(screen.getByRole("button", { name: /sign in/i }));
    expect(await screen.findByText("Enter your username.")).toBeVisible();
    expect(screen.getByText("Enter your password.")).toBeVisible();
    expect(screen.getByLabelText(/username/i)).toHaveFocus();
    expect(screen.getByLabelText(/username/i)).toHaveAttribute("aria-invalid", "true");
    expect(post).not.toHaveBeenCalled();
  });

  it("shows its messages in the new language after a switch", async () => {
    renderRoutes(routes, {
      client: fakeClient({ post: vi.fn() }),
      path: "/login",
      config: { ...DEV_CONFIG, locales: ["en", "ru"] },
    });
    await userEvent.click(screen.getByRole("button", { name: /sign in/i }));
    expect(await screen.findByText("Enter your username.")).toBeVisible();
    await userEvent.selectOptions(screen.getByRole("combobox"), "ru");
    expect(await screen.findByText(ru.login.enterUsername)).toBeVisible();
    expect(ru.login.enterUsername).toBe("Введите имя пользователя.");
    expect(screen.queryByText("Enter your username.")).toBeNull();
  });

  it("signs in and follows a safe next path", async () => {
    const post = vi.fn().mockResolvedValue({ user: { id: "1", username: "admin" } });
    const client = fakeClient({ post });
    const { router } = renderRoutes(routes, { client, path: "/login?next=/models/users" });
    await userEvent.type(screen.getByLabelText(/username/i), "admin");
    await userEvent.type(screen.getByLabelText(/password/i), "pw-admin");
    await userEvent.click(screen.getByRole("button", { name: /sign in/i }));
    await waitFor(() => {
      expect(router.state.location.pathname).toBe("/models/users");
    });
    expect(post).toHaveBeenCalledWith("/auth/login", {
      username: "admin",
      password: "pw-admin",
    });
  });

  it("ignores an unsafe next path", async () => {
    const client = fakeClient({
      post: vi.fn().mockResolvedValue({ user: { id: "1", username: "admin" } }),
    });
    const { router } = renderRoutes(routes, {
      client,
      path: "/login?next=//evil.example",
    });
    await userEvent.type(screen.getByLabelText(/username/i), "admin");
    await userEvent.type(screen.getByLabelText(/password/i), "pw");
    await userEvent.click(screen.getByRole("button", { name: /sign in/i }));
    await waitFor(() => {
      expect(router.state.location.pathname).toBe("/");
    });
  });

  it("shows the server's error without revealing which part was wrong", async () => {
    const client = fakeClient({
      post: vi
        .fn()
        .mockRejectedValue(
          new ApiError(401, "invalid_credentials", "Invalid username or password."),
        ),
    });
    renderRoutes(routes, { client, path: "/login" });
    await userEvent.type(screen.getByLabelText(/username/i), "admin");
    await userEvent.type(screen.getByLabelText(/password/i), "wrong");
    await userEvent.click(screen.getByRole("button", { name: /sign in/i }));
    expect(await screen.findByText("Invalid username or password.")).toBeInTheDocument();
    expect(screen.getByLabelText(/password/i)).toHaveValue("");
  });

  it("sends an already signed-in admin straight to next", async () => {
    const queryClient = new QueryClient();
    queryClient.setQueryData(queryKeys.me, { user: { id: "1", username: "admin" } });
    const { router } = renderRoutes(routes, {
      client: fakeClient(),
      path: "/login?next=/models/users",
      queryClient,
    });
    await waitFor(() => {
      expect(router.state.location.pathname).toBe("/models/users");
    });
  });

  it("stays on the login page during sign-out even while the cache still has the user", async () => {
    const queryClient = new QueryClient();
    queryClient.setQueryData(queryKeys.me, { user: { id: "1", username: "admin" } });
    const { router } = renderRoutes(routes, { client: fakeClient(), path: "/", queryClient });
    await router.navigate("/login", { replace: true, state: { signedOut: true } });
    expect(await screen.findByRole("button", { name: /sign in/i })).toBeVisible();
    expect(router.state.location.pathname).toBe("/login");
  });
});
