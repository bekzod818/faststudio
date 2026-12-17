import { act, fireEvent, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { Layout } from "@/app/Layout";
import { LoginPage } from "@/pages/LoginPage";
import type { AppConfig } from "@/lib/config";
import { TEST_CONFIG, fakeClient, renderRoutes } from "@/test/render";

import { THEME_STORAGE_KEY } from "./theme";
import { ThemeToggle } from "./ThemeToggle";
import { Brand } from "./Brand";

const LOGO = "/admin/branding/logo.0123abcd.svg";
const LOGO_DARK = "/admin/branding/logo-dark.4567ef01.svg";
const TITLE = "Acme Studio";

function config(overrides: Partial<AppConfig> = {}): AppConfig {
  return { ...TEST_CONFIG, title: TITLE, ...overrides };
}

/** The title alone, as one text node: what the admin shows without a theme. */
function expectPlainTitle(element: HTMLElement) {
  expect(element.childNodes).toHaveLength(1);
  expect(element.firstChild?.nodeType).toBe(Node.TEXT_NODE);
  expect(element).toHaveTextContent(TITLE);
}

/** Never settles: the layout renders its chrome without data. */
const pending = () => new Promise<never>(() => undefined);

function renderBrand(overrides: Partial<AppConfig> = {}) {
  return renderRoutes(
    [
      {
        path: "/",
        element: (
          <>
            <h1>
              <Brand title={TITLE} logoClassName="h-8" />
            </h1>
            <ThemeToggle />
          </>
        ),
      },
    ],
    { client: fakeClient(), config: config(overrides) },
  );
}

describe("Brand", () => {
  beforeEach(() => {
    localStorage.clear();
    document.documentElement.classList.remove("dark");
  });

  it("shows only the title text without a logo", () => {
    renderBrand();
    expect(screen.queryByRole("img")).toBeNull();
    const heading = screen.getByRole("heading", { level: 1 });
    expect(heading).toHaveAccessibleName(TITLE);
    // No theme, no change: the title is plain text, with no wrapper.
    expectPlainTitle(heading);
  });

  it("shows the logo with the title as its alt text, and one accessible name", () => {
    renderBrand({ logoUrl: LOGO });
    const logo = screen.getByRole("img", { name: TITLE });
    expect(logo).toHaveAttribute("src", LOGO);
    expect(logo).toHaveAttribute("alt", TITLE);
    expect(logo).toHaveClass("h-8", "w-auto");
    expect(logo).not.toHaveAttribute("style");
    // The visible title stays next to the logo, but is named once.
    expect(screen.getByText(TITLE)).toBeVisible();
    expect(screen.getByRole("heading", { level: 1 })).toHaveAccessibleName(TITLE);
  });

  it("switches to the dark logo with the dark theme and back", async () => {
    renderBrand({ logoUrl: LOGO, logoDarkUrl: LOGO_DARK });
    const toggle = () => userEvent.click(screen.getByRole("button", { name: /theme/i }));
    await toggle(); // light
    expect(screen.getByRole("img", { name: TITLE })).toHaveAttribute("src", LOGO);
    await toggle(); // dark
    expect(document.documentElement).toHaveClass("dark");
    expect(screen.getByRole("img", { name: TITLE })).toHaveAttribute("src", LOGO_DARK);
    await toggle(); // system (light in jsdom)
    expect(screen.getByRole("img", { name: TITLE })).toHaveAttribute("src", LOGO);
  });

  it("keeps the logo in dark mode when there is no dark logo", () => {
    localStorage.setItem(THEME_STORAGE_KEY, "dark");
    renderBrand({ logoUrl: LOGO, logoDarkUrl: null });
    expect(document.documentElement).toHaveClass("dark");
    expect(screen.getByRole("img", { name: TITLE })).toHaveAttribute("src", LOGO);
  });

  it("hides a logo that fails to load, and shows the next one", async () => {
    renderBrand({ logoUrl: LOGO, logoDarkUrl: LOGO_DARK });
    act(() => {
      fireEvent.error(screen.getByRole("img", { name: TITLE }));
    });
    expect(screen.queryByRole("img")).toBeNull();
    const heading = screen.getByRole("heading", { level: 1 });
    expect(heading).toHaveAccessibleName(TITLE);
    expectPlainTitle(heading);
    // The dark logo is another file: it gets its own chance.
    const toggle = () => userEvent.click(screen.getByRole("button", { name: /theme/i }));
    await toggle(); // light: still the broken logo
    expect(screen.queryByRole("img")).toBeNull();
    await toggle(); // dark
    expect(screen.getByRole("img", { name: TITLE })).toHaveAttribute("src", LOGO_DARK);
  });
});

describe("logo placement", () => {
  beforeEach(() => {
    localStorage.clear();
    document.documentElement.classList.remove("dark");
  });

  it("shows the logo beside the title in the layout's home link", () => {
    renderRoutes([{ path: "/", element: <Layout /> }], {
      client: fakeClient({ get: vi.fn(pending) }),
      config: config({ logoUrl: LOGO }),
    });
    const home = screen.getByRole("link", { name: TITLE });
    expect(within(home).getByRole("img", { name: TITLE })).toHaveAttribute("src", LOGO);
    expect(within(home).getByText(TITLE)).toBeVisible();
  });

  it("keeps the layout's home link plain without a logo", () => {
    renderRoutes([{ path: "/", element: <Layout /> }], {
      client: fakeClient({ get: vi.fn(pending) }),
      config: config(),
    });
    const home = screen.getByRole("link", { name: TITLE });
    expect(within(home).queryByRole("img")).toBeNull();
    expectPlainTitle(home);
  });

  it("shows the logo in the login heading, which keeps the title as its name", () => {
    localStorage.setItem(THEME_STORAGE_KEY, "dark");
    renderRoutes([{ path: "/login", element: <LoginPage /> }], {
      client: fakeClient(),
      path: "/login",
      config: config({ logoUrl: LOGO, logoDarkUrl: LOGO_DARK }),
    });
    const heading = screen.getByRole("heading", { level: 1, name: TITLE });
    expect(within(heading).getByRole("img", { name: TITLE })).toHaveAttribute("src", LOGO_DARK);
    expect(within(heading).getByText(TITLE)).toBeVisible();
  });

  it("keeps the login heading plain without a logo", () => {
    renderRoutes([{ path: "/login", element: <LoginPage /> }], {
      client: fakeClient(),
      path: "/login",
      config: config(),
    });
    const heading = screen.getByRole("heading", { level: 1, name: TITLE });
    expect(within(heading).queryByRole("img")).toBeNull();
    expectPlainTitle(heading);
  });
});
