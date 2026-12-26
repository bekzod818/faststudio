import { QueryClient } from "@tanstack/react-query";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { ApiError } from "@/api/client";
import { queryKeys } from "@/api/hooks";
import { LoginPage } from "./LoginPage";
import { ru } from "@/i18n/ru";
import { uz } from "@/i18n/uz";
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

  describe("sign-in notice (ADR-0031 §1)", () => {
    const notice = {
      en: "Demo: viewer / silkroad-viewer\nData resets every 30 minutes.",
      ru: "Демо: viewer / silkroad-viewer",
    };

    it("shows the notice as plain text above the form, line breaks kept", () => {
      renderRoutes(routes, {
        client: fakeClient(),
        path: "/login",
        config: { ...DEV_CONFIG, locales: ["en", "ru"], loginNotice: notice },
      });
      const region = screen.getByRole("region", { name: "Notice" });
      const text = within(region).getByText(/Data resets every 30 minutes\./);
      expect(text.textContent).toBe(notice.en);
      expect(text).toHaveClass("whitespace-pre-line");
      expect(text).not.toHaveAttribute("style");
      // Read before the form: it comes first in the document order.
      const username = screen.getByLabelText(/username/i);
      expect(
        region.compareDocumentPosition(username) & Node.DOCUMENT_POSITION_FOLLOWING,
      ).toBeTruthy();
    });

    it("never parses the notice as markup", () => {
      const markup = '<b>bold</b> <a href="https://example.com">link</a><img src=x>';
      renderRoutes(routes, {
        client: fakeClient(),
        path: "/login",
        config: { ...DEV_CONFIG, locales: ["en"], loginNotice: { en: markup } },
      });
      const region = screen.getByRole("region", { name: "Notice" });
      expect(region).toHaveTextContent(markup);
      expect(region.querySelector("b, a, img")).toBeNull();
      expect(screen.queryByRole("link")).toBeNull();
    });

    it("follows a language switch without a reload", async () => {
      renderRoutes(routes, {
        client: fakeClient(),
        path: "/login",
        config: { ...DEV_CONFIG, locales: ["en", "ru"], loginNotice: notice },
      });
      expect(screen.getByRole("region", { name: "Notice" })).toHaveTextContent(/Data resets/);
      await userEvent.selectOptions(screen.getByRole("combobox"), "ru");
      const region = screen.getByRole("region", { name: ru.login.notice });
      expect(region).toHaveTextContent(notice.ru);
      expect(region).not.toHaveTextContent(/Data resets/);
    });

    it("falls back to English, not to another configured locale, without a text", async () => {
      renderRoutes(routes, {
        client: fakeClient(),
        path: "/login",
        config: {
          ...DEV_CONFIG,
          locales: ["ru", "uz", "en"],
          locale: "ru",
          loginNotice: { ru: notice.ru, en: "Hello" },
        },
      });
      await userEvent.selectOptions(screen.getByRole("combobox"), "uz");
      expect(screen.getByRole("region", { name: uz.login.notice })).toHaveTextContent("Hello");
    });

    it("shows no notice when neither the active locale nor English has a text", async () => {
      renderRoutes(routes, {
        client: fakeClient(),
        path: "/login",
        config: {
          ...DEV_CONFIG,
          locales: ["ru", "uz", "en"],
          locale: "ru",
          loginNotice: { ru: notice.ru },
        },
      });
      await userEvent.selectOptions(screen.getByRole("combobox"), "ru");
      expect(screen.getByRole("region", { name: ru.login.notice })).toHaveTextContent(notice.ru);
      await userEvent.selectOptions(screen.getByRole("combobox"), "uz");
      expect(screen.queryByRole("region")).toBeNull();
    });

    it("falls back to English when neither has a text", async () => {
      renderRoutes(routes, {
        client: fakeClient(),
        path: "/login",
        config: {
          ...DEV_CONFIG,
          locales: ["ru", "en"],
          locale: "ru",
          loginNotice: { en: "Hello" },
        },
      });
      expect(screen.getByRole("region", { name: "Notice" })).toHaveTextContent("Hello");
      await userEvent.selectOptions(screen.getByRole("combobox"), "ru");
      expect(screen.getByRole("region", { name: ru.login.notice })).toHaveTextContent("Hello");
    });

    it("renders nothing without a notice", () => {
      renderRoutes(routes, { client: fakeClient(), path: "/login" });
      expect(screen.queryByRole("region")).toBeNull();
      expect(screen.getByRole("button", { name: /sign in/i })).toBeVisible();
    });
  });
});
