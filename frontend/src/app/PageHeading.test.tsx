import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";

import { applyDocument, documentTitle, useI18n } from "@/i18n/locale";
import { LocaleSwitcher } from "@/i18n/LocaleSwitcher";
import { DEV_CONFIG, type AppConfig } from "@/lib/config";
import { ConfigProvider } from "@/lib/ConfigProvider";

import { PageHeading } from "./PageHeading";

const CONFIG: AppConfig = {
  ...DEV_CONFIG,
  title: "Shop",
  locale: "en",
  locales: ["en", "ru"],
  titles: { en: "Shop", ru: "Магазин" },
};

/** A page whose heading is a catalog text, as the dashboard's is. */
function Dashboard() {
  const { t } = useI18n();
  return <PageHeading>{t("dashboard.title")}</PageHeading>;
}

function renderPage(page: ReactNode, config: AppConfig = CONFIG) {
  return render(
    <ConfigProvider value={config}>
      <QueryClientProvider client={new QueryClient()}>
        <LocaleSwitcher />
        {page}
      </QueryClientProvider>
    </ConfigProvider>,
  );
}

describe("documentTitle", () => {
  it("puts the page before the admin title", () => {
    expect(documentTitle("Products", "Shop")).toBe("Products · Shop");
  });

  it("is the admin title alone without a page", () => {
    expect(documentTitle(null, "Shop")).toBe("Shop");
    expect(documentTitle("", "Shop")).toBe("Shop");
  });
});

describe("PageHeading (#155, #156)", () => {
  it("is the page's h1, focusable by script only", () => {
    renderPage(<PageHeading>Products</PageHeading>);
    const heading = screen.getByRole("heading", { level: 1, name: "Products" });
    expect(heading).toHaveAttribute("tabindex", "-1");
  });

  it("names the page in the document title", () => {
    renderPage(<PageHeading>Products</PageHeading>);
    expect(document.title).toBe("Products · Shop");
  });

  it("follows a heading that changes", () => {
    const { rerender } = renderPage(<PageHeading>Product 1</PageHeading>);
    rerender(
      <ConfigProvider value={CONFIG}>
        <QueryClientProvider client={new QueryClient()}>
          <PageHeading>Product 2</PageHeading>
        </QueryClientProvider>
      </ConfigProvider>,
    );
    expect(document.title).toBe("Product 2 · Shop");
  });

  it("gives the title back to the admin when the page goes", () => {
    const { unmount } = renderPage(<PageHeading>Products</PageHeading>);
    unmount();
    expect(document.title).toBe("Shop");
  });

  it("stays right after a locale switch: the page and the admin title in the new locale", async () => {
    renderPage(<Dashboard />);
    expect(document.title).toBe("Dashboard · Shop");
    await userEvent.selectOptions(screen.getByRole("combobox", { name: "Language" }), "ru");
    expect(document.title).toBe("Панель · Магазин");
  });

  it("keeps the page when only the locale's admin title is applied", () => {
    renderPage(<PageHeading>Products</PageHeading>);
    applyDocument("ru", CONFIG);
    expect(document.title).toBe("Products · Магазин");
  });
});
