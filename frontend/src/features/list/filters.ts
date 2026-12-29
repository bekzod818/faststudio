// Values of relation and range list filters (ADR-0032), checked the way the
// server parses them (faststudio/query/_params.py), so a link the SPA builds
// or accepts from the URL never comes back as `400 invalid_query`.
//
// Range bounds are kept as wire values: the URL, the list request and the
// export link carry the same strings. Datetime bounds of timezone-aware
// columns carry the browser's offset; naive columns get wall-clock time.

import type { FieldMeta, FilterMeta } from "@/api/contract.gen";
import { translate } from "@/i18n/locale";
import { hasForbiddenCharacters } from "@/lib/text";

export type RangeKind = Extract<FilterMeta["kind"], `${string}_range`>;
export type Bound = "gte" | "lte";
/** Applied bounds of a range filter, as wire values; a missing bound is open. */
export interface Bounds {
  gte?: string;
  lte?: string;
}

export const RANGE_KINDS: readonly RangeKind[] = ["date_range", "datetime_range", "number_range"];
export const BOUNDS: readonly Bound[] = ["gte", "lte"];

/** Same limits as the server (`MAX_FILTER_NUMBER_LENGTH`, `MAX_FILTER_DATETIME_LENGTH`). */
export const MAX_NUMBER_LENGTH = 40;
export const MAX_DATETIME_LENGTH = 40;

const NUMBER = /^(-?)([0-9]+)(?:\.([0-9]+))?$/u;
const DATE = /^([0-9]{4})-([0-9]{2})-([0-9]{2})$/u;
// As the server: to the minute at least, hours 00-23, at most six fraction
// digits, optionally `Z` or `±hh:mm`.
const DATETIME =
  /^([0-9]{4})-([0-9]{2})-([0-9]{2})T([01][0-9]|2[0-3]):([0-5][0-9])(?::([0-5][0-9])(?:\.([0-9]{1,6}))?)?(Z|[+-][0-9]{2}:[0-9]{2})?$/u;
/** What a `datetime-local` input gives: seconds only when the browser shows them. */
const LOCAL_INPUT =
  /^([0-9]{4})-([0-9]{2})-([0-9]{2})T([01][0-9]|2[0-3]):([0-5][0-9])(?::[0-5][0-9](?:\.[0-9]+)?)?$/u;
const INTEGER_KEY = /^-?[0-9]{1,19}$/u;
const UUID_KEY = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/iu;
/** The end of the chosen minute, so an inclusive "to" keeps every row in it. */
const END_OF_MINUTE = ":59.999999";

export function isRangeKind(kind: string): kind is RangeKind {
  return (RANGE_KINDS as readonly string[]).includes(kind);
}

function pad(n: number, width = 2): string {
  return String(Math.abs(n)).padStart(width, "0");
}

/** A UTC timestamp in ms for a calendar date and time, or null if there is no such day. */
function utcMillis(
  year: number,
  month: number,
  day: number,
  hours = 0,
  minutes = 0,
  seconds = 0,
): number | null {
  // Python's date range: years 1-9999 (year 0 is refused by the server).
  if (year < 1 || month < 1 || month > 12 || day < 1) return null;
  const date = new Date(0);
  date.setUTCFullYear(year, month - 1, day); // not Date.UTC: it maps years 0-99 to 19xx
  date.setUTCHours(hours, minutes, seconds, 0);
  if (date.getUTCFullYear() !== year || date.getUTCMonth() !== month - 1) return null;
  return date.getUTCDate() === day ? date.getTime() : null;
}

function isValidDate(raw: string): boolean {
  const match = DATE.exec(raw);
  return match !== null && utcMillis(Number(match[1]), Number(match[2]), Number(match[3])) !== null;
}

interface ParsedDateTime {
  /**
   * Microseconds since the epoch, as if the wall clock were UTC, minus the
   * offset. A bigint: past the year 2255 they no longer fit a float exactly.
   */
  micros: bigint;
  /** Offset in minutes east of UTC; null when the value has none. */
  offset: number | null;
}

function parseDateTime(raw: string): ParsedDateTime | null {
  if (raw.length > MAX_DATETIME_LENGTH) return null;
  const match = DATETIME.exec(raw);
  if (match === null) return null;
  const [, year, month, day, hours, minutes, seconds, fraction, zone] = match;
  const millis = utcMillis(
    Number(year),
    Number(month),
    Number(day),
    Number(hours),
    Number(minutes),
    Number(seconds ?? "0"),
  );
  if (millis === null) return null;
  let offset: number | null = null;
  if (zone === "Z") offset = 0;
  else if (zone !== undefined) {
    const sign = zone.startsWith("-") ? -1 : 1;
    const zoneHours = Number(zone.slice(1, 3));
    const zoneMinutes = Number(zone.slice(4, 6));
    // Python's offsets are strictly within ±24 hours, minutes below 60.
    if (zoneHours > 23 || zoneMinutes > 59) return null;
    offset = sign * (zoneHours * 60 + zoneMinutes);
  }
  const micros =
    (BigInt(millis) - BigInt((offset ?? 0) * 60_000)) * 1000n +
    BigInt((fraction ?? "").padEnd(6, "0") || "0");
  return { micros, offset };
}

/** Python's datetime range in UTC microseconds: 0001-01-01 to 9999-12-31T23:59:59.999999. */
const MIN_MICROS = BigInt(utcMillis(1, 1, 1) ?? 0) * 1000n;
const MAX_MICROS = BigInt(utcMillis(9999, 12, 31, 23, 59, 59) ?? 0) * 1000n + 999_999n;

/** The browser's offset for a local time, as `±hh:mm`. */
export function localOffset(date: Date): string {
  const minutes = -date.getTimezoneOffset();
  const sign = minutes < 0 ? "-" : "+";
  return `${sign}${pad(Math.trunc(minutes / 60))}:${pad(minutes % 60)}`;
}

function localWallClock(date: Date): string {
  return (
    `${pad(date.getFullYear(), 4)}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}` +
    `T${pad(date.getHours())}:${pad(date.getMinutes())}`
  );
}

/**
 * A `datetime-local` input value as a wire bound, or null if it is not a
 * date and time. Aware columns get the browser's local time with its offset
 * (the instant the browser picks for that wall clock, DST included); naive
 * columns get the wall clock as typed. "To" is the end of the chosen minute.
 */
export function dateTimeToWire(input: string, bound: Bound, timezoneAware: boolean): string | null {
  const match = LOCAL_INPUT.exec(input);
  if (match === null) return null;
  const [, year, month, day, hours, minutes] = match.map(Number);
  if (
    year === undefined ||
    month === undefined ||
    day === undefined ||
    hours === undefined ||
    minutes === undefined ||
    utcMillis(year, month, day, hours, minutes) === null
  ) {
    return null;
  }
  const suffix = bound === "lte" ? END_OF_MINUTE : "";
  if (!timezoneAware) return `${input.slice(0, 16)}${suffix}`;
  const date = new Date(0);
  date.setFullYear(year, month - 1, day);
  date.setHours(hours, minutes, 0, 0);
  if (Number.isNaN(date.getTime())) return null;
  return `${localWallClock(date)}${suffix}${localOffset(date)}`;
}

/** A wire datetime bound as a `datetime-local` value (minute precision). */
export function wireToDateTimeInput(wire: string, timezoneAware: boolean): string {
  const parsed = parseDateTime(wire);
  if (parsed === null) return "";
  if (!timezoneAware) return wire.slice(0, 16);
  // No offset on an aware column means UTC, as on the server.
  return localWallClock(new Date(Number(parsed.micros / 1000n)));
}

function validNumber(field: FieldMeta, raw: string): boolean {
  if (raw.length > MAX_NUMBER_LENGTH) return false;
  const match = NUMBER.exec(raw);
  if (match === null) return false;
  if (field.type !== "integer") return true;
  return match[3] === undefined && withinIntegerRange(field, raw);
}

function withinIntegerRange(field: FieldMeta, raw: string): boolean {
  const value = BigInt(raw);
  const { min_value: low, max_value: high } = field;
  if (low !== null && Number.isInteger(low) && value < BigInt(low)) return false;
  return !(high !== null && Number.isInteger(high) && value > BigInt(high));
}

/** Whether `raw` is a bound the server accepts for this filter. */
export function validBound(kind: RangeKind, field: FieldMeta, raw: string): boolean {
  switch (kind) {
    case "date_range":
      return isValidDate(raw);
    case "datetime_range": {
      const parsed = parseDateTime(raw);
      if (parsed === null) return false;
      // Naive columns refuse an offset. On aware ones the server converts to
      // UTC, which must stay within years 1-9999.
      if (field.timezone !== true) return parsed.offset === null;
      return parsed.micros >= MIN_MICROS && parsed.micros <= MAX_MICROS;
    }
    case "number_range":
      return validNumber(field, raw);
  }
}

/** Sign, then digits: compares plain-notation numbers exactly. */
function compareNumbers(a: string, b: string): number {
  const [, signA = "", wholeA = "", fractionA = ""] = NUMBER.exec(a) ?? [];
  const [, signB = "", wholeB = "", fractionB = ""] = NUMBER.exec(b) ?? [];
  const width = Math.max(fractionA.length, fractionB.length);
  const digitsA = `${wholeA}${fractionA.padEnd(width, "0")}`.replace(/^0+/u, "");
  const digitsB = `${wholeB}${fractionB.padEnd(width, "0")}`.replace(/^0+/u, "");
  const negativeA = signA === "-" && digitsA !== "";
  const negativeB = signB === "-" && digitsB !== "";
  if (negativeA !== negativeB) return negativeA ? -1 : 1;
  const magnitude =
    digitsA.length !== digitsB.length
      ? digitsA.length - digitsB.length
      : digitsA < digitsB
        ? -1
        : digitsA > digitsB
          ? 1
          : 0;
  return negativeA ? -magnitude : magnitude;
}

/** Whether `gte` is not after `lte` (the server refuses it otherwise). Bounds must be valid. */
export function boundsInOrder(kind: RangeKind, bounds: Bounds): boolean {
  const { gte, lte } = bounds;
  if (gte === undefined || lte === undefined) return true;
  switch (kind) {
    case "date_range":
      return gte <= lte;
    case "datetime_range": {
      // Aware: instants (no offset is UTC). Naive: wall clocks, which never carry an offset.
      const from = parseDateTime(gte);
      const to = parseDateTime(lte);
      return from === null || to === null || from.micros <= to.micros;
    }
    case "number_range":
      return compareNumbers(gte, lte) <= 0;
  }
}

/** Whether `raw` is a key of the relation's target type, or `null` for a nullable field. */
export function validRelationValue(field: FieldMeta, raw: string): boolean {
  if (raw === "null") return field.nullable;
  if (raw === "" || raw.includes("\u0000")) return false;
  switch (field.relation?.value_type) {
    case "integer":
      // Within the foreign-key column's range, as the server parses it.
      return INTEGER_KEY.test(raw) && withinIntegerRange(field, raw);
    case "decimal":
      // Plain notation, like a number bound.
      return raw.length <= MAX_NUMBER_LENGTH && NUMBER.test(raw);
    case "uuid":
      return UUID_KEY.test(raw);
    default:
      return !hasForbiddenCharacters(raw);
  }
}

export type BoundResult = { ok: true; value: string | null } | { ok: false; message: string };

/** An input's text as a wire bound (null: no bound), or a message saying what to fix. */
export function inputToBound(
  kind: RangeKind,
  field: FieldMeta,
  bound: Bound,
  text: string,
): BoundResult {
  const { t } = translate();
  const input = text.trim();
  if (input === "") return { ok: true, value: null };
  switch (kind) {
    case "date_range":
      return isValidDate(input)
        ? { ok: true, value: input }
        : { ok: false, message: t("form.errors.date") };
    case "datetime_range": {
      const wire = dateTimeToWire(input, bound, field.timezone === true);
      return wire !== null && validBound(kind, field, wire)
        ? { ok: true, value: wire }
        : { ok: false, message: t("form.errors.dateTime") };
    }
    case "number_range": {
      if (input.length > MAX_NUMBER_LENGTH || !NUMBER.test(input)) {
        return { ok: false, message: t("form.errors.number") };
      }
      if (field.type !== "integer") return { ok: true, value: input };
      if (input.includes(".")) return { ok: false, message: t("form.errors.wholeNumber") };
      const value = BigInt(input);
      const { min_value: low, max_value: high } = field;
      if (low !== null && Number.isInteger(low) && value < BigInt(low)) {
        return { ok: false, message: t("form.errors.atLeast", { min: String(low) }) };
      }
      if (high !== null && Number.isInteger(high) && value > BigInt(high)) {
        return { ok: false, message: t("form.errors.atMost", { max: String(high) }) };
      }
      return { ok: true, value: input };
    }
  }
}

/** A wire bound as the text of its input ("" when the bound is open). */
export function boundToInput(kind: RangeKind, field: FieldMeta, wire: string | undefined): string {
  if (wire === undefined) return "";
  return kind === "datetime_range" ? wireToDateTimeInput(wire, field.timezone === true) : wire;
}
