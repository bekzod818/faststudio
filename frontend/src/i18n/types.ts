/** The locales this SPA ships catalogs for (ADR-0025 §1). */
export const SUPPORTED_LOCALES = ["en", "uz", "ru"] as const;
export type Locale = (typeof SUPPORTED_LOCALES)[number];

export function isLocale(value: unknown): value is Locale {
  return typeof value === "string" && (SUPPORTED_LOCALES as readonly string[]).includes(value);
}

/** The CLDR plural categories `Intl.PluralRules` can return. */
export type PluralCategory = "zero" | "one" | "two" | "few" | "many" | "other";

/** A message with one form per plural category of its locale; `other` is always present. */
export type PluralEntry = Partial<Record<Exclude<PluralCategory, "other">, string>> & {
  other: string;
};

/** The shape every catalog has: `en` with its literal strings widened. */
export type CatalogOf<T> = {
  [K in keyof T]: T[K] extends string
    ? string
    : T[K] extends { other: string }
      ? PluralEntry
      : CatalogOf<T[K]>;
};

/** Dotted paths to the plain messages of `T`. */
export type MessagePath<T, P extends string = ""> = {
  [K in keyof T & string]: T[K] extends string
    ? `${P}${K}`
    : T[K] extends { other: string }
      ? never
      : MessagePath<T[K], `${P}${K}.`>;
}[keyof T & string];

/** Dotted paths to the plural messages of `T`. */
export type PluralPath<T, P extends string = ""> = {
  [K in keyof T & string]: T[K] extends string
    ? never
    : T[K] extends { other: string }
      ? `${P}${K}`
      : PluralPath<T[K], `${P}${K}.`>;
}[keyof T & string];

/** The value at a dotted path. */
export type At<T, Path extends string> = Path extends `${infer Head}.${infer Rest}`
  ? Head extends keyof T
    ? At<T[Head], Rest>
    : never
  : Path extends keyof T
    ? T[Path]
    : never;

/** The `{name}` placeholders of a message (every form, for plural entries). */
export type Placeholders<S> = S extends string
  ? S extends `${string}{${infer Name}}${infer Rest}`
    ? Name | Placeholders<Rest>
    : never
  : S extends Record<string, string>
    ? { [K in keyof S]: Placeholders<S[K]> }[keyof S]
    : never;

/** A placeholder value; numbers are written with `String()` (no grouping). */
export type ParamValue = string | number;

/** The params a message takes: none, or exactly its placeholders. */
export type ParamsOf<S, V = ParamValue> = [Placeholders<S>] extends [never]
  ? []
  : [params: Record<Placeholders<S>, V>];
