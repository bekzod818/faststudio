// Catalog parity (ADR-0025 §8): every catalog has exactly the keys of `en`,
// the same placeholders in each message, and exactly its own locale's
// plural categories.
import { en } from "./en";
import { CATALOGS } from "./translate";
import { SUPPORTED_LOCALES, type Locale } from "./types";

type Node = string | { readonly [key: string]: Node };

const CATEGORIES = new Set(["zero", "one", "two", "few", "many", "other"]);

function isPlural(node: Node): node is Record<string, string> {
  return typeof node === "object" && "other" in node;
}

/** Every message: its dotted key and its node (a string or a plural entry). */
function entries(node: Node, prefix = ""): [string, Node][] {
  if (typeof node === "string" || isPlural(node)) return [[prefix, node]];
  return Object.entries(node).flatMap(([key, child]) =>
    entries(child, prefix === "" ? key : `${prefix}.${key}`),
  );
}

/**
 * A plural entry's host noun: `{name}` (singular) and `{plural}` are one
 * slot. A locale whose plural categories do not follow the host's two forms
 * (Russian `one` also covers 21, 31, ...) may use one of them throughout.
 */
const HOST_NOUN = new Set(["name", "plural"]);

function placeholders(node: Node): string[] {
  const forms = typeof node === "string" ? [node] : Object.values(node).map(String);
  const names = forms.flatMap((form) => [...form.matchAll(/\{(\w+)\}/gu)].map((m) => m[1] ?? ""));
  return [...new Set(names)].sort();
}

const source = new Map(entries(en));

describe.each(SUPPORTED_LOCALES)("the %s catalog", (locale: Locale) => {
  const catalog = new Map(entries(CATALOGS[locale]));
  const categories = new Intl.PluralRules(locale).resolvedOptions().pluralCategories;

  it("has exactly the keys of en", () => {
    expect([...catalog.keys()].sort()).toEqual([...source.keys()].sort());
  });

  it("has the placeholders of en in every message", () => {
    for (const [key, node] of catalog) {
      const english = source.get(key) ?? "";
      const slots = (value: Node) => {
        const names = placeholders(value);
        if (!isPlural(value)) return names;
        return [
          ...new Set(names.map((name) => (HOST_NOUN.has(name) ? "{host noun}" : name))),
        ].sort();
      };
      expect({ key, names: slots(node) }).toEqual({ key, names: slots(english) });
    }
  });

  it("has the locale's plural categories, and plurals only where en has them", () => {
    for (const [key, node] of catalog) {
      const english = source.get(key) ?? "";
      expect({ key, plural: isPlural(node) }).toEqual({ key, plural: isPlural(english) });
      if (isPlural(node)) {
        expect({ key, forms: Object.keys(node).sort() }).toEqual({
          key,
          forms: [...categories].sort(),
        });
      }
    }
  });

  it("has no empty messages", () => {
    for (const [key, node] of catalog) {
      const forms = typeof node === "string" ? [node] : Object.values(node).map(String);
      for (const form of forms)
        expect({ key, form: form.trim() === "" }).toEqual({ key, form: false });
    }
  });
});

it("never names a group key like a plural category", () => {
  // A group with a key such as `other` would be read as a plural entry.
  const groups = (node: Node, prefix: string): string[] =>
    typeof node === "string" || isPlural(node)
      ? []
      : Object.entries(node).flatMap(([key, child]) => [
          ...(CATEGORIES.has(key) ? [`${prefix}${key}`] : []),
          ...groups(child, `${prefix}${key}.`),
        ]);
  expect(groups(en, "")).toEqual([]);
});

/** Texts that read the same as in English: placeholders, punctuation and units. */
const SAME_AS_ENGLISH: Record<"uz" | "ru", ReadonlySet<string>> = {
  uz: new Set([
    "dashboard.chart.hint",
    "actions.title",
    "form.file.megabytes",
    "form.file.kilobytes",
  ]),
  ru: new Set(["dashboard.chart.hint", "actions.title"]),
};

describe("the host noun slot of plural entries", () => {
  it("still needs one of {name} and {plural}", () => {
    const slot = (node: Node) =>
      [...new Set(placeholders(node).map((n) => (HOST_NOUN.has(n) ? "{host noun}" : n)))].sort();
    expect(slot({ one: "{count}", other: "{count}" })).not.toEqual(slot(en.actions.records));
    expect(slot({ one: "{plural}: {count}", other: "{plural}: {count}" })).toEqual(
      slot(en.actions.records),
    );
  });
});

describe.each(["uz", "ru"] as const)("the %s translation", (locale) => {
  it("leaves no message in English (M53)", () => {
    const left = [...new Map(entries(CATALOGS[locale])).entries()]
      .filter(([key, node]) => {
        const english = source.get(key) ?? "";
        const forms = (value: Node) =>
          typeof value === "string" ? [value] : Object.values(value).map(String);
        return forms(node).some((form) => forms(english).includes(form));
      })
      .map(([key]) => key)
      .filter((key) => !SAME_AS_ENGLISH[locale].has(key));
    expect(left).toEqual([]);
  });
});
