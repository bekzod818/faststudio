import { useSyncExternalStore } from "react";

import type { AppConfig } from "@/lib/config";
import { translatorFor, type Translator } from "./translate";
import type { Locale } from "./types";

/** Where the admin's own choice is kept (ADR-0025 §3). */
export const LOCALE_STORAGE_KEY = "faststudio:locale";

/** Each language named in itself, for the switcher (ADR-0025 §7). */
export const LOCALE_NAMES: Readonly<Record<Locale, string>> = {
  en: "English",
  uz: "Oʻzbekcha",
  ru: "Русский",
};

let active: Locale = "en";
const listeners = new Set<() => void>();

/** The locale the SPA renders in and sends as `Accept-Language`. */
export function getLocale(): Locale {
  return active;
}

export function subscribeLocale(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

/** Make `locale` the active one and re-render every `useI18n()` user. */
export function setActiveLocale(locale: Locale): void {
  if (locale === active) return;
  active = locale;
  for (const listener of listeners) listener();
}

/** The active translator, for code outside React (API errors, validators). */
export function translate(): Translator {
  return translatorFor(active);
}

/** The active translator; the component re-renders when the locale changes. */
export function useI18n(): Translator {
  return translatorFor(useSyncExternalStore(subscribeLocale, getLocale));
}

/** The stored choice when it is still one of the admin's locales. */
export function storedLocale(config: AppConfig, storage: Storage | undefined): Locale | null {
  let stored: string | null = null;
  try {
    stored = storage?.getItem(LOCALE_STORAGE_KEY) ?? null;
  } catch {
    // Storage may be disabled (privacy settings): fall back to the server's choice.
  }
  return config.locales.find((locale) => locale === stored) ?? null;
}

/** Start-up order (ADR-0025 §3): the stored choice, else the negotiated locale. */
export function initialLocale(config: AppConfig, storage: Storage | undefined): Locale {
  return storedLocale(config, storage) ?? config.locale;
}

/** `Admin(title=)` in `locale`: the server resolved one per locale, or there is one. */
export function titleFor(config: AppConfig, locale: Locale): string {
  return config.titles[locale] ?? config.title;
}

/**
 * `Admin(login_notice=)` in `locale`, or null without one (ADR-0031 §1). The
 * server resolves a text for every configured locale (ADR-0025: the default
 * locale, then `en`); the client falls back the same way should one be missing,
 * the first configured locale standing in for the default.
 */
export function noticeFor(config: AppConfig, locale: Locale): string | null {
  const notice = config.loginNotice;
  const first = config.locales[0];
  return notice[locale] ?? (first === undefined ? undefined : notice[first]) ?? notice.en ?? null;
}

/** The admin title in the active locale. */
export function useTitle(config: AppConfig): string {
  return titleFor(config, useI18n().locale);
}

/** The heading of the page on screen, if one is shown: the document title starts with it. */
let pageName: string | null = null;

/** `<page> · <admin title>` (WCAG 2.4.2), or the admin title alone without a page. */
export function documentTitle(page: string | null, adminTitle: string): string {
  return page === null || page === "" ? adminTitle : `${page} · ${adminTitle}`;
}

/** `<html lang>` and the document title of `locale`, keeping the page on screen. */
export function applyDocument(locale: Locale, config: AppConfig, doc: Document = document): void {
  doc.documentElement.lang = locale;
  doc.title = documentTitle(pageName, titleFor(config, locale));
}

/** Name the page on screen (null: none) and update the title in the active locale. */
export function setPageName(
  name: string | null,
  config: AppConfig,
  doc: Document = document,
): void {
  pageName = name;
  doc.title = documentTitle(name, titleFor(config, active));
}

/** Remember `locale` for the next visit; storage errors are ignored. */
export function storeLocale(locale: Locale, storage: Storage | undefined): void {
  try {
    storage?.setItem(LOCALE_STORAGE_KEY, locale);
  } catch {
    // Not stored: the next visit follows the browser again.
  }
}

/** `localStorage`, or undefined where reading it throws (sandboxed frames). */
export function browserStorage(): Storage | undefined {
  try {
    return globalThis.localStorage;
  } catch {
    return undefined;
  }
}
