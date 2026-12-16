import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { DEV_CONFIG, type AppConfig } from "@/lib/config";
import { ConfigProvider } from "@/lib/ConfigProvider";

import {
  LOCALE_STORAGE_KEY,
  applyDocument,
  getLocale,
  initialLocale,
  setActiveLocale,
  storeLocale,
  translate,
  useI18n,
} from "./locale";
import { LocaleSwitcher } from "./LocaleSwitcher";

const CONFIG: AppConfig = {
  ...DEV_CONFIG,
  title: "Shop",
  locale: "uz",
  locales: ["en", "uz", "ru"],
  titles: { en: "Shop", uz: "Do'kon", ru: "Магазин" },
};

function storage(value: string | null): Storage {
  return { getItem: () => value } as unknown as Storage;
}

const broken = {
  getItem: () => {
    throw new DOMException("denied", "SecurityError");
  },
  setItem: () => {
    throw new DOMException("full", "QuotaExceededError");
  },
} as unknown as Storage;

describe("initialLocale (ADR-0025 §3)", () => {
  it("prefers the stored choice when the admin still has it", () => {
    expect(initialLocale(CONFIG, storage("ru"))).toBe("ru");
  });

  it.each([null, "de", "<script>", ""])("otherwise uses the negotiated locale: %s", (stored) => {
    expect(initialLocale(CONFIG, storage(stored))).toBe("uz");
  });

  it("ignores a stored locale the admin no longer has", () => {
    expect(initialLocale({ ...CONFIG, locales: ["en", "uz"] }, storage("ru"))).toBe("uz");
  });

  it("survives storage that throws or is missing", () => {
    expect(initialLocale(CONFIG, broken)).toBe("uz");
    expect(initialLocale(CONFIG, undefined)).toBe("uz");
    expect(() => {
      storeLocale("ru", broken);
    }).not.toThrow();
  });
});

describe("applyDocument", () => {
  it("sets <html lang> and the title of the locale", () => {
    applyDocument("ru", CONFIG);
    expect(document.documentElement.lang).toBe("ru");
    expect(document.title).toBe("Магазин");
  });

  it("uses the one title when there is no title per locale", () => {
    applyDocument("en", { ...CONFIG, titles: {} });
    expect(document.documentElement.lang).toBe("en");
    expect(document.title).toBe("Shop");
  });
});

function Probe() {
  const { locale, t } = useI18n();
  return <p data-testid="probe">{`${locale}:${t("common.loading")}`}</p>;
}

function renderWith(config: AppConfig, queryClient = new QueryClient()) {
  return render(
    <ConfigProvider value={config}>
      <QueryClientProvider client={queryClient}>
        <LocaleSwitcher />
        <Probe />
      </QueryClientProvider>
    </ConfigProvider>,
  );
}

describe("the active locale", () => {
  it("re-renders every useI18n() user when it changes", () => {
    renderWith(CONFIG);
    expect(screen.getByTestId("probe")).toHaveTextContent("en:Loading…");
    act(() => {
      setActiveLocale("ru");
    });
    expect(screen.getByTestId("probe")).toHaveTextContent(/^ru:/u);
    expect(translate().locale).toBe("ru");
  });
});

describe("LocaleSwitcher", () => {
  it("is not shown with one locale", () => {
    renderWith({ ...CONFIG, locales: ["en"], locale: "en" });
    expect(screen.queryByRole("combobox")).not.toBeInTheDocument();
  });

  it("names each language in itself, in the admin's order", () => {
    renderWith({ ...CONFIG, locales: ["ru", "en"] });
    const options = screen.getAllByRole("option");
    expect(options.map((option) => option.textContent)).toEqual(["Русский", "English"]);
    expect(options.map((option) => option.getAttribute("lang"))).toEqual(["ru", "en"]);
  });

  it("switches: stores the choice, updates the page and refetches every query", async () => {
    const queryClient = new QueryClient();
    const invalidate = vi.spyOn(queryClient, "invalidateQueries");
    renderWith(CONFIG, queryClient);
    const select = screen.getByRole("combobox", { name: "Language" });
    expect(select).toHaveValue("en");

    await userEvent.selectOptions(select, "ru");

    expect(getLocale()).toBe("ru");
    expect(select).toHaveValue("ru");
    expect(screen.getByTestId("probe")).toHaveTextContent(/^ru:/u);
    expect(localStorage.getItem(LOCALE_STORAGE_KEY)).toBe("ru");
    expect(document.documentElement.lang).toBe("ru");
    expect(document.title).toBe("Магазин");
    expect(invalidate).toHaveBeenCalledTimes(1);
    expect(invalidate).toHaveBeenCalledWith();
  });
});
