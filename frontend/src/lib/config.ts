import { isLocale, type Locale } from "@/i18n/types";

/** In-app absolute path such as `/admin` or `/proxy/admin` (never `//host`). */
const APP_PATH = /^\/(?!\/)[^\s\\]*$/u;

function isAppPath(value: unknown): value is string {
  return typeof value === "string" && APP_PATH.test(value) && !value.includes("://");
}

/**
 * Validate the server-rendered block. Hand-written (no zod) so the boot path
 * stays small; unknown keys are ignored, as before.
 */
function parseBlock(raw: unknown): AppConfig | null {
  if (typeof raw !== "object" || raw === null || Array.isArray(raw)) return null;
  const block = raw as Record<string, unknown>;
  const { schema_version: version, base_url: baseUrl, api_url: apiUrl, title } = block;
  const offset = block.max_list_offset;
  if (
    version !== "1" ||
    !isAppPath(baseUrl) ||
    !isAppPath(apiUrl) ||
    typeof title !== "string" ||
    title.length === 0 ||
    typeof offset !== "number" ||
    !Number.isSafeInteger(offset) ||
    offset <= 0
  ) {
    return null;
  }
  const locales = parseLocales(block);
  if (locales === null) return null;
  const logoUrl = parseLogoUrl(block.logo_url);
  const logoDarkUrl = parseLogoUrl(block.logo_dark_url);
  if (logoUrl === undefined || logoDarkUrl === undefined) return null;
  const loginNotice = parseLoginNotice(block.login_notice);
  if (loginNotice === null) return null;
  return {
    schemaVersion: version,
    baseUrl,
    apiUrl,
    title,
    maxListOffset: offset,
    ...locales,
    logoUrl,
    logoDarkUrl,
    loginNotice,
  };
}

/**
 * The sign-in notice per locale (ADR-0031 §1): missing means none; present
 * but malformed is refused, as for `titles`. The text stays plain text: it is
 * only ever rendered as a React text node.
 */
function parseLoginNotice(value: unknown): AppConfig["loginNotice"] | null {
  if (value === undefined) return {};
  if (typeof value !== "object" || value === null || Array.isArray(value)) return null;
  const resolved: Partial<Record<Locale, string>> = {};
  for (const [key, text] of Object.entries(value as Record<string, unknown>)) {
    if (!isLocale(key) || typeof text !== "string" || text === "") return null;
    resolved[key] = text;
  }
  return resolved;
}

/**
 * A logo URL (ADR-0026 §5): missing or null means no logo; anything but an
 * in-app absolute path is refused (`undefined`), so no image ever comes
 * from another origin.
 */
function parseLogoUrl(value: unknown): string | null | undefined {
  if (value === undefined || value === null) return null;
  return isAppPath(value) ? value : undefined;
}

type LocaleConfig = Pick<AppConfig, "locale" | "locales" | "titles">;

/**
 * `locale`, `locales` and `titles` (ADR-0025 §3). Missing keys take their
 * defaults (an English-only admin); present but malformed ones are refused.
 */
function parseLocales(block: Record<string, unknown>): LocaleConfig | null {
  const { locale = "en", locales = ["en"], titles = {} } = block;
  if (!isLocale(locale) || !Array.isArray(locales) || locales.length === 0) return null;
  if (!locales.every(isLocale) || new Set(locales).size !== locales.length) return null;
  if (!locales.includes(locale)) return null;
  if (typeof titles !== "object" || titles === null || Array.isArray(titles)) return null;
  const resolved: Partial<Record<Locale, string>> = {};
  for (const [key, value] of Object.entries(titles as Record<string, unknown>)) {
    if (!isLocale(key) || typeof value !== "string" || value === "") return null;
    resolved[key] = value;
  }
  return { locale, locales, titles: resolved };
}

export interface AppConfig {
  schemaVersion: "1";
  /** Mount path as the browser sees it, without a trailing slash. */
  baseUrl: string;
  /** JSON API base path, e.g. `/admin/api/v1`. */
  apiUrl: string;
  title: string;
  /** Lists never skip this many rows: see `lastReachablePage`. */
  maxListOffset: number;
  /** The locale the server negotiated for this page. */
  locale: Locale;
  /** The admin's locales, in order; the switcher shows when there are several. */
  locales: readonly Locale[];
  /** The title per locale, when the host gave one per locale. */
  titles: Readonly<Partial<Record<Locale, string>>>;
  /** The theme's logo, an in-app absolute path; null without one. */
  logoUrl: string | null;
  /** The theme's dark-mode logo when it differs from the logo; null otherwise. */
  logoDarkUrl: string | null;
  /** `Admin(login_notice=)` per locale, resolved by the server; empty without one. */
  loginNotice: Readonly<Partial<Record<Locale, string>>>;
}

/** Used by `pnpm dev` (Vite serves index.html without the server-rendered block). */
export const DEV_CONFIG: AppConfig = {
  schemaVersion: "1",
  baseUrl: "/admin",
  apiUrl: "/admin/api/v1",
  title: "FastStudio (dev)",
  maxListOffset: 10_000,
  locale: "en",
  locales: ["en", "uz", "ru"],
  titles: {},
  logoUrl: null,
  logoDarkUrl: null,
  loginNotice: {},
};

/**
 * Read the runtime config the server renders into index.html (ADR-0005).
 *
 * @throws Error when the block exists but is malformed: never guess an API origin.
 */
export function readConfig(doc: Document = document): AppConfig {
  const element = doc.getElementById("fs-config");
  if (element === null) {
    return DEV_CONFIG;
  }
  let raw: unknown;
  try {
    raw = JSON.parse(element.textContent);
  } catch {
    throw new Error("FastStudio: the runtime config block is not valid JSON.");
  }
  const config = parseBlock(raw);
  if (config === null) {
    throw new Error("FastStudio: the runtime config block is invalid.");
  }
  return config;
}
