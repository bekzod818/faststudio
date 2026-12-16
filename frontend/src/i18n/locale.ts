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

/** The admin title in the active locale. */
export function useTitle(config: AppConfig): string {
  return titleFor(config, useI18n().locale);
}

/** `<html lang>` and the page title of `locale`. */
export function applyDocument(locale: Locale, config: AppConfig, doc: Document = document): void {
  doc.documentElement.lang = locale;
  doc.title = titleFor(config, locale);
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
