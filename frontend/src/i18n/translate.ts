import { createElement, Fragment, type ReactNode } from "react";

import { en } from "./en";
import { ru } from "./ru";
import type {
  At,
  CatalogOf,
  Locale,
  MessagePath,
  ParamsOf,
  ParamValue,
  PluralEntry,
  PluralPath,
  Placeholders,
} from "./types";
import { uz } from "./uz";

export type Catalog = CatalogOf<typeof en>;
export type MessageKey = MessagePath<typeof en>;
export type PluralKey = PluralPath<typeof en>;

/** The params of a plural message besides `{count}`, which `plural()` fills. */
type ExtraPlaceholders<K extends PluralKey> = Exclude<Placeholders<At<typeof en, K>>, "count">;
type PluralParams<K extends PluralKey> = [ExtraPlaceholders<K>] extends [never]
  ? []
  : [params: Record<ExtraPlaceholders<K>, ParamValue>];

export const CATALOGS: Readonly<Record<Locale, Catalog>> = { en, uz, ru };

const PLACEHOLDER = /\{(\w+)\}/gu;

function lookup(catalog: Catalog, key: string): unknown {
  let node: unknown = catalog;
  for (const part of key.split(".")) {
    if (typeof node !== "object" || node === null) return undefined;
    node = (node as Record<string, unknown>)[part];
  }
  return node;
}

/** Fill `{name}` placeholders; unknown names stay as written. */
export function fill(template: string, params: Readonly<Record<string, ParamValue>> = {}): string {
  return template.replace(PLACEHOLDER, (match, name: string) =>
    Object.hasOwn(params, name) ? String(params[name]) : match,
  );
}

export interface Translator {
  readonly locale: Locale;
  /** A message, with its `{name}` placeholders filled. */
  t: <K extends MessageKey>(key: K, ...params: ParamsOf<At<typeof en, K>>) => string;
  /** The form of a plural message for `count` (`Intl.PluralRules`), `{count}` filled. */
  plural: <K extends PluralKey>(key: K, count: number, ...params: PluralParams<K>) => string;
  /** Like `t`, but placeholders may be React nodes (e.g. a `<strong>` name). */
  rich: <K extends MessageKey>(
    key: K,
    ...params: ParamsOf<At<typeof en, K>, ReactNode>
  ) => ReactNode;
}

function message(locale: Locale, key: string): unknown {
  const found = lookup(CATALOGS[locale], key);
  return found === undefined ? lookup(en, key) : found;
}

function textOf(locale: Locale, key: string): string {
  const found = message(locale, key);
  return typeof found === "string" ? found : key;
}

/** The form of `entry` that `rules` picks for `count`; `other` when the locale's form is missing. */
export function pluralForm(entry: PluralEntry, rules: Intl.PluralRules, count: number): string {
  return entry[rules.select(count)] ?? entry.other;
}

function createTranslator(locale: Locale): Translator {
  const rules = new Intl.PluralRules(locale);
  return {
    locale,
    t(key, ...params) {
      return fill(textOf(locale, key), params[0]);
    },
    plural(key, count, ...params) {
      const entry = message(locale, key) as PluralEntry | undefined;
      const form = entry === undefined ? key : pluralForm(entry, rules, count);
      return fill(form, { ...(params[0] as Record<string, ParamValue> | undefined), count });
    },
    rich(key, ...params) {
      const values = (params[0] ?? {}) as Record<string, ReactNode>;
      const parts: ReactNode[] = [];
      let last = 0;
      const template = textOf(locale, key);
      for (const match of template.matchAll(PLACEHOLDER)) {
        const name = match[1] ?? "";
        if (!Object.hasOwn(values, name)) continue;
        parts.push(template.slice(last, match.index), values[name]);
        last = match.index + match[0].length;
      }
      parts.push(template.slice(last));
      return createElement(Fragment, null, ...parts);
    },
  };
}

const translators = new Map<Locale, Translator>();

/** The translator of `locale`; one per locale, so its identity is stable. */
export function translatorFor(locale: Locale): Translator {
  let translator = translators.get(locale);
  if (translator === undefined) {
    translator = createTranslator(locale);
    translators.set(locale, translator);
  }
  return translator;
}
