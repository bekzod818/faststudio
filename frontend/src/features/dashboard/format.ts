/**
 * Display formatting for dashboard numbers and date buckets (ADR-0024 §5, §6).
 *
 * Widget values are ints, floats, decimal strings (exact, at the column's
 * scale) or ISO date/datetime strings. Decimal strings are never converted to
 * a float for display: their integer part is grouped as a BigInt.
 */

export type Bucket = "day" | "week" | "month";

const DECIMAL = /^([+-]?)(\d+)(?:\.(\d+))?$/u;
const DATE = /^(\d{4})-(\d{2})-(\d{2})$/u;
const MONTH = /^(\d{4})-(\d{2})$/u;
const DATETIME = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}/u;
const OFFSET = /(?:Z|[+-]\d{2}:?\d{2})$/u;

function decimalSeparator(locale: string | undefined): string {
  const parts = new Intl.NumberFormat(locale).formatToParts(1.5);
  return parts.find((part) => part.type === "decimal")?.value ?? ".";
}

function minusSign(locale: string | undefined): string {
  const parts = new Intl.NumberFormat(locale).formatToParts(-1);
  return parts.find((part) => part.type === "minusSign")?.value ?? "-";
}

/** A number or a decimal string for display, grouped in the locale; never rounded. */
export function formatNumber(value: number | string, locale?: string): string {
  if (typeof value === "number") {
    // Shortest round-trip digits of a float; integers are grouped.
    return new Intl.NumberFormat(locale, { maximumFractionDigits: 20 }).format(value);
  }
  const match = DECIMAL.exec(value);
  if (match === null) return value;
  const [, sign = "", whole = "0", fraction] = match;
  const grouped = new Intl.NumberFormat(locale).format(BigInt(whole));
  const text =
    fraction === undefined ? grouped : `${grouped}${decimalSeparator(locale)}${fraction}`;
  return sign === "-" ? `${minusSign(locale)}${text}` : text;
}

function utcDate(year: string, month: string, day: string): Date | null {
  const date = new Date(0);
  date.setUTCFullYear(Number(year), Number(month) - 1, Number(day)); // Date.UTC maps 0-99 to 19xx
  // Reject rolled-over dates such as 2026-02-31.
  if (date.getUTCMonth() !== Number(month) - 1 || date.getUTCDate() !== Number(day)) return null;
  return date;
}

/**
 * A metric value for display. Dates and datetimes keep their ISO text in
 * `dateTime` (for a `<time>` element).
 */
export function displayValue(
  value: number | string,
  locale?: string,
): { text: string; dateTime: string | null } {
  if (typeof value === "string") {
    const date = DATE.exec(value);
    if (date !== null) {
      const parsed = utcDate(date[1] ?? "", date[2] ?? "", date[3] ?? "");
      if (parsed !== null) {
        const text = new Intl.DateTimeFormat(locale, {
          dateStyle: "medium",
          timeZone: "UTC",
        }).format(parsed);
        return { text, dateTime: value };
      }
    }
    if (DATETIME.test(value)) {
      // With an offset: the instant, in local time. Without one: the stored
      // wall-clock time, shown as is (formatted in UTC so it never shifts).
      const aware = OFFSET.test(value);
      const parsed = new Date(aware ? value : `${value}Z`);
      if (!Number.isNaN(parsed.getTime())) {
        const text = new Intl.DateTimeFormat(locale, {
          dateStyle: "medium",
          timeStyle: "short",
          ...(aware ? {} : { timeZone: "UTC" }),
        }).format(parsed);
        return { text, dateTime: value };
      }
    }
  }
  return { text: formatNumber(value, locale), dateTime: null };
}

/**
 * An ISO bucket start (`YYYY-MM-DD` for days and weeks, `YYYY-MM` for months)
 * for display. Buckets are UTC, so they are formatted in UTC.
 */
export function formatBucket(
  key: string,
  bucket: Bucket,
  style: "short" | "long",
  locale?: string,
): string {
  if (bucket === "month") {
    const match = MONTH.exec(key);
    const parsed = match === null ? null : utcDate(match[1] ?? "", match[2] ?? "", "01");
    if (parsed === null) return key;
    // Always a four-digit year: "Jan 26" would read as a day.
    return new Intl.DateTimeFormat(locale, {
      month: "short",
      year: "numeric",
      timeZone: "UTC",
    }).format(parsed);
  }
  const match = DATE.exec(key);
  const parsed = match === null ? null : utcDate(match[1] ?? "", match[2] ?? "", match[3] ?? "");
  if (parsed === null) return key;
  const options: Intl.DateTimeFormatOptions =
    style === "short"
      ? { month: "short", day: "numeric", timeZone: "UTC" }
      : { dateStyle: "medium", timeZone: "UTC" };
  return new Intl.DateTimeFormat(locale, options).format(parsed);
}
