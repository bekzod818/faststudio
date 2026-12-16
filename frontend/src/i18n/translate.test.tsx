import { render, screen } from "@testing-library/react";

import { fill, pluralForm, translatorFor } from "./translate";

describe("fill", () => {
  it("fills placeholders; numbers are written without grouping", () => {
    expect(fill("{a} and {b}", { a: "x", b: 12000 })).toBe("x and 12000");
  });

  it("leaves unknown placeholders as written, and never reads inherited names", () => {
    expect(fill("{a} {toString} {missing}", { a: "x" })).toBe("x {toString} {missing}");
  });

  it("never re-reads a filled value as a template", () => {
    expect(fill("{a}", { a: "{b}", b: "no" })).toBe("{b}");
  });
});

describe("translatorFor", () => {
  const en = translatorFor("en");

  it("is one object per locale", () => {
    expect(translatorFor("ru")).toBe(translatorFor("ru"));
    expect(translatorFor("ru")).not.toBe(en);
    expect(translatorFor("uz").locale).toBe("uz");
  });

  it("translates messages with their placeholders", () => {
    expect(en.t("common.loading")).toBe("Loading…");
    expect(en.t("common.add", { name: "product" })).toBe("Add product");
  });

  it("picks the plural form and fills the count", () => {
    expect(en.plural("common.records", 1)).toBe("1 record");
    expect(en.plural("common.records", 0)).toBe("0 records");
    expect(en.plural("actions.records", 1, { name: "product", plural: "products" })).toBe(
      "1 product",
    );
    expect(en.plural("actions.records", 3, { name: "product", plural: "products" })).toBe(
      "3 products",
    );
  });

  it("renders React nodes in placeholders", () => {
    render(<p>{en.rich("dashboard.noModels", { code: <code>admin.register(...)</code> })}</p>);
    expect(screen.getByText("admin.register(...)").tagName).toBe("CODE");
    expect(screen.getByText(/No models are registered yet/u).textContent).toBe(
      "No models are registered yet. Use admin.register(...).",
    );
  });
});

describe("pluralForm", () => {
  // A Russian entry, as M53 will write them: four forms.
  const entry = {
    one: "{count} запись",
    few: "{count} записи",
    many: "{count} записей",
    other: "{count} записи",
  };
  const ru = new Intl.PluralRules("ru");

  it.each([
    [1, "{count} запись"],
    [21, "{count} запись"],
    [3, "{count} записи"],
    [5, "{count} записей"],
    [11, "{count} записей"],
    [1.5, "{count} записи"],
  ])("uses the Russian form for %d", (count, form) => {
    expect(pluralForm(entry, ru, count)).toBe(form);
  });

  it("falls back to other when the locale's form is missing", () => {
    expect(pluralForm({ other: "x" }, ru, 1)).toBe("x");
  });
});
