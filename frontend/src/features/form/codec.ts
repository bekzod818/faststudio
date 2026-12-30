// Converts between wire values (the API contract) and form input values.
// Mirrors the server's rules from docs/api-contract.md ("Writes"); the
// server stays authoritative and its 422 details are shown per field.

import type { FieldMeta, JsonValue } from "@/api/contract.gen";
import { searchLength as characterCount } from "@/features/list/query";
import { translate } from "@/i18n/locale";
import { parseWireDateTime } from "@/lib/datetime";

/**
 * A file or image field (ADR-0023): the file's name (null when empty), and
 * the upload token once a new file is uploaded. The token is what is sent.
 */
export interface FileValue {
  name: string | null;
  token: string | null;
}

/**
 * Text inputs hold strings, checkboxes booleans, many-to-many fields lists of
 * keys, file fields a `FileValue`.
 */
export type FormValue = string | boolean | string[] | FileValue;
export type FormValues = Record<string, FormValue>;
export type Mode = "create" | "edit";
export type Parsed =
  { kind: "value"; value: JsonValue } | { kind: "omit" } | { kind: "error"; message: string };

const MAX_TEXT = 65_535;
const INTEGER = /^-?[0-9]{1,19}$/u;
// No overlapping repetitions: linear even on long hostile input.
const FLOAT = /^-?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][-+]?[0-9]+)?$/u;
// Plain or exponent notation; requests may use either (docs/api-contract.md).
const DECIMAL = /^[-+]?([0-9]*)(?:\.([0-9]*))?(?:[eE]([-+]?[0-9]+))?$/u;
/** The server's `_MAX_UNCONSTRAINED_DIGITS`: digits on each side of the point. */
const MAX_UNCONSTRAINED_DIGITS = 1000n;
const DATE = /^\d{4}-\d{2}-\d{2}$/u;
const LOCAL_DATETIME = /^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2})(:\d{2})?$/u;
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/iu;

/**
 * Whether the form edits (and sends) a field. `truncated` lists the record's
 * many-to-many fields with more links than `max_items` (`Row.truncated`): the
 * form only sees part of their set, so it must never send them.
 */
export function isEditable(
  field: FieldMeta,
  mode: Mode,
  truncated: ReadonlySet<string> = new Set(),
): boolean {
  if (field.readonly || field.type === "unsupported") return false;
  if (field.type === "many_to_many" && truncated.has(field.name)) return false;
  return mode === "create" || !field.create_only;
}

function ok(value: JsonValue): Parsed {
  return { kind: "value", value };
}

function error(message: string): Parsed {
  return { kind: "error", message };
}

function isValidDate(text: string): boolean {
  if (!DATE.test(text)) return false;
  const date = new Date(`${text}T00:00:00Z`);
  return !Number.isNaN(date.getTime()) && date.toISOString().startsWith(text);
}

// min_value/max_value arrive as JSON numbers, so the 64-bit bounds are off by
// one after conversion (2^63 - 1 becomes 2^63). The server is authoritative.
function parseInteger(text: string, field: FieldMeta): Parsed {
  if (!INTEGER.test(text)) return error(translate().t("form.errors.wholeNumber"));
  const big = BigInt(text);
  if (field.min_value !== null && big < BigInt(field.min_value)) {
    return error(translate().t("form.errors.atLeast", { min: String(field.min_value) }));
  }
  if (field.max_value !== null && big > BigInt(field.max_value)) {
    return error(translate().t("form.errors.atMost", { max: String(field.max_value) }));
  }
  const number = Number(text);
  // Beyond 2^53 JSON numbers lose precision: the server accepts digit strings.
  return ok(Number.isSafeInteger(number) ? number : big.toString());
}

/** Drop trailing zeros in linear time (`/0+$/` is quadratic on "1000…0001"). */
function withoutTrailingZeros(digits: string): string {
  let end = digits.length;
  while (end > 0 && digits[end - 1] === "0") {
    end -= 1;
  }
  return digits.slice(0, end);
}

/**
 * The server's `fits_numeric` (query/_keys.py, #176): whether a
 * `Numeric(precision, scale)` column stores the value unchanged. Digits are
 * counted without leading zeros and without trailing zeros ("12.50" has one
 * fraction digit); exponents use BigInt, so a huge one cannot overflow.
 */
function parseDecimal(text: string, field: FieldMeta): Parsed {
  const match = DECIMAL.exec(text);
  const whole = match?.[1] ?? "";
  const point = match?.[2] ?? "";
  if (match === null || whole.length + point.length === 0) {
    return error(translate().t("form.errors.decimal"));
  }
  // Like Python's Decimal.as_tuple(): all digits, the exponent of the last one.
  let exponent = BigInt(match[3] ?? "0") - BigInt(point.length);
  const digits = `${whole}${point}`.replace(/^0+/u, "");
  const significant = withoutTrailingZeros(digits);
  if (significant === "") {
    // A zero fits, unless written with an exponent no driver binds.
    return (exponent < 0n ? -exponent : exponent) <= MAX_UNCONSTRAINED_DIGITS
      ? ok(text)
      : error(translate().t("form.errors.decimal"));
  }
  exponent += BigInt(digits.length - significant.length); // trailing zeros into the exponent
  const fraction = exponent < 0n ? -exponent : 0n;
  const integerDigits = BigInt(significant.length) + exponent;
  const integer = integerDigits > 0n ? integerDigits : 0n;
  if (field.precision === null) {
    // Writes also check pydantic's decimal_places, which a scale alone sets.
    if (field.scale !== null && fraction > BigInt(field.scale)) {
      return error(translate().t("form.errors.places", { count: String(field.scale) }));
    }
    if (fraction > MAX_UNCONSTRAINED_DIGITS) {
      return error(
        translate().t("form.errors.places", { count: String(MAX_UNCONSTRAINED_DIGITS) }),
      );
    }
    if (integer > MAX_UNCONSTRAINED_DIGITS) {
      return error(
        translate().t("form.errors.digits", { count: String(MAX_UNCONSTRAINED_DIGITS) }),
      );
    }
    return ok(text);
  }
  // No scale (or scale 0) means no fraction digits, as on the server.
  const places = field.scale ?? 0;
  if (fraction > BigInt(places)) {
    return error(
      places === 0
        ? translate().t("form.errors.wholeNumber")
        : translate().t("form.errors.places", { count: String(places) }),
    );
  }
  const wholeLimit = field.precision - places;
  if (integer > BigInt(wholeLimit)) {
    return error(translate().t("form.errors.digits", { count: wholeLimit }));
  }
  return ok(text);
}

function parseDateTime(text: string, field: FieldMeta): Parsed {
  const match = LOCAL_DATETIME.exec(text);
  if (match === null) return error(translate().t("form.errors.dateTime"));
  const local = `${match[1] ?? ""}${match[2] ?? ":00"}`;
  if (field.timezone === true) {
    const date = new Date(local); // interpreted in the browser's time zone
    if (Number.isNaN(date.getTime())) return error(translate().t("form.errors.dateTime"));
    return ok(date.toISOString());
  }
  return isValidDate(local.slice(0, 10)) ? ok(local) : error(translate().t("form.errors.dateTime"));
}

function parseText(text: string, field: FieldMeta): Parsed {
  if (text.includes("\u0000")) return error(translate().t("form.errors.nul"));
  const limit = field.max_length ?? MAX_TEXT;
  if (characterCount(text) > limit)
    return error(translate().t("form.errors.length", { count: limit }));
  return ok(text);
}

const TIME = /^([01][0-9]|2[0-3]):[0-5][0-9](:[0-5][0-9](\.[0-9]{1,6})?)?$/u;

/** ISO `HH:MM[:SS[.ffffff]]`, without a timezone (ADR-0019 §8). */
function parseTime(text: string): Parsed {
  return TIME.test(text) ? ok(text) : error(translate().t("form.errors.time"));
}

function parsePresent(field: FieldMeta, raw: string): Parsed {
  const text = field.type === "string" || field.type === "text" ? raw : raw.trim();
  switch (field.type) {
    case "string":
    case "text":
      return parseText(text, field);
    case "integer":
      return parseInteger(text, field);
    case "float": {
      const number = Number(text);
      return FLOAT.test(text) && Number.isFinite(number)
        ? ok(number)
        : error(translate().t("form.errors.number"));
    }
    case "decimal":
      return parseDecimal(text, field);
    case "boolean":
      return text === "true"
        ? ok(true)
        : text === "false"
          ? ok(false)
          : error(translate().t("form.errors.boolean"));
    case "enum":
      return field.choices?.some((choice) => choice.value === text)
        ? ok(text)
        : error(translate().t("form.errors.choice"));
    case "date":
      return isValidDate(text) ? ok(text) : error(translate().t("form.errors.date"));
    case "time":
      return parseTime(text);
    case "datetime":
      return parseDateTime(text, field);
    case "json":
      return parseJson(text);
    case "uuid":
      return UUID.test(text) ? ok(text.toLowerCase()) : error(translate().t("form.errors.uuid"));
    case "foreign_key":
      return field.relation?.value_type === "integer" ? parseInteger(text, field) : ok(text);
    default:
      return error(translate().t("form.errors.readonly"));
  }
}

const INTEGER_LITERAL = /^-?[0-9]+$/u;
const MAX_JSON_INTEGER = Number.MAX_SAFE_INTEGER;

/**
 * Parse JSON with the server's rules: finite numbers, integers within
 * ±(2^53 - 1). JSON.parse turns 1e400 into Infinity (sent as null) and
 * rounds big integers, so both would silently change the stored value.
 * Where the browser exposes each number's source text (JSON.parse source
 * access), only integer literals are range-checked, as on the server;
 * elsewhere any integral value beyond 2^53 is refused (stricter).
 */
function parseJson(text: string): Parsed {
  // Mutated inside the reviver: an object, so the type checker sees the writes.
  const found: { problem: string | null } = { problem: null };
  let parsed: unknown;
  try {
    parsed = JSON.parse(text, (_key, value: unknown, context?: { source?: string }) => {
      if (typeof value !== "number" || found.problem !== null) return value;
      if (!Number.isFinite(value)) {
        found.problem = translate().t("form.errors.jsonFinite");
      } else if (Number.isInteger(value) && !Number.isSafeInteger(value)) {
        const source = context?.source;
        if (source === undefined || INTEGER_LITERAL.test(source)) {
          found.problem = translate().t("form.errors.jsonInteger", { max: MAX_JSON_INTEGER });
        }
      }
      return value;
    });
  } catch {
    return error(translate().t("form.errors.json"));
  }
  return found.problem === null ? ok(parsed) : error(found.problem);
}

/** Selected many-to-many keys -> the list the server expects (ADR-0010). */
function parseKeys(field: FieldMeta, keys: string[]): Parsed {
  if (field.max_items !== null && keys.length > field.max_items) {
    return error(translate().t("form.errors.maxItems", { count: String(field.max_items) }));
  }
  if (new Set(keys).size !== keys.length) return error(translate().t("form.errors.unique"));
  const values: JsonValue[] = [];
  for (const key of keys) {
    if (field.relation?.value_type !== "integer") {
      values.push(key);
      continue;
    }
    const parsed = parseInteger(key, field);
    if (parsed.kind !== "value") return error(translate().t("form.errors.fromList"));
    values.push(parsed.value);
  }
  return ok(values);
}

/** Whether a field holds a `FileValue` (an upload field). */
export function isFileField(field: FieldMeta): boolean {
  return field.type === "file" || field.type === "image";
}

/** A file field's value: a new upload sends its token, a removed file null. */
function parseFile(field: FieldMeta, value: FileValue, mode: Mode): Parsed {
  if (value.token !== null) return ok(value.token);
  if (value.name !== null) return { kind: "omit" }; // the stored file, unchanged
  if (mode === "create")
    return field.required ? error(translate().t("form.errors.required")) : { kind: "omit" };
  return field.nullable ? ok(null) : error(translate().t("form.errors.required"));
}

/** Form value -> wire value (or an error / "leave it out"). */
export function fromFormValue(field: FieldMeta, value: FormValue, mode: Mode): Parsed {
  if (typeof value === "boolean") return ok(value);
  if (Array.isArray(value)) return parseKeys(field, value);
  if (typeof value === "object") return parseFile(field, value, mode);
  if (isFileField(field)) return parseFile(field, { name: null, token: null }, mode);
  const isText = field.type === "string" || field.type === "text";
  const empty = isText ? value === "" : value.trim() === "";
  if (!empty) return parsePresent(field, value);
  if (mode === "create")
    return field.required ? error(translate().t("form.errors.required")) : { kind: "omit" };
  if (field.nullable) return ok(null);
  return isText ? ok("") : error(translate().t("form.errors.required"));
}

function pad(n: number): string {
  return String(n).padStart(2, "0");
}

function localInput(date: Date): string {
  return (
    `${String(date.getFullYear())}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}` +
    `T${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`
  );
}

/** Wire value -> form value. */
export function toFormValue(field: FieldMeta, value: unknown): FormValue {
  if (field.type === "many_to_many") {
    // Keys as strings, the same form as the keys of `Row.many_labels`.
    return Array.isArray(value)
      ? value.map((key) => (typeof key === "string" ? key : JSON.stringify(key)))
      : [];
  }
  if (isFileField(field)) {
    // `{"name": ...}` (ADR-0023); the stored key never reaches the client.
    const name: unknown =
      typeof value === "object" && value !== null
        ? (value as Record<string, unknown>).name
        : undefined;
    return { name: typeof name === "string" ? name : null, token: null };
  }
  if (field.type === "boolean" && !field.nullable) return value === true;
  if (value === null || value === undefined) return "";
  if (field.type === "boolean") return value === true ? "true" : "false";
  if (field.type === "json") return JSON.stringify(value, null, 2);
  if (field.type === "datetime" && typeof value === "string") {
    if (field.timezone === true) {
      // Naive values from timezone-aware columns are UTC (e.g. SQLite).
      const date = parseWireDateTime(value, true);
      return Number.isNaN(date.getTime()) ? value : localInput(date);
    }
    return value.slice(0, 19);
  }
  // <input type="time"> takes at most milliseconds; an unchanged value is not sent.
  if (field.type === "time" && typeof value === "string") return value.slice(0, 12);
  return typeof value === "string" ? value : JSON.stringify(value);
}

/** Starting values: the record's values when editing, else published defaults. */
export function initialValues(
  fields: FieldMeta[],
  data: Record<string, unknown> | undefined,
): FormValues {
  const values: FormValues = {};
  for (const field of fields) {
    values[field.name] = toFormValue(field, data === undefined ? field.default : data[field.name]);
  }
  return values;
}

function sameValue(a: FormValue | undefined, b: FormValue | undefined): boolean {
  if (Array.isArray(a) && Array.isArray(b)) {
    return a.length === b.length && a.every((item, index) => item === b[index]);
  }
  if (isFile(a) && isFile(b)) return a.name === b.name && a.token === b.token;
  return a === b;
}

/** Fields whose value differs from `initial` (lists compared by content). */
export function changedNames(values: FormValues, initial: FormValues): Set<string> {
  return new Set(Object.keys(values).filter((name) => !sameValue(values[name], initial[name])));
}

/**
 * Build the request body; on edit only `changed` fields are sent. Fields
 * the form may not edit (`isEditable`, with the record's `truncated` fields)
 * are never sent.
 */
export function buildBody(
  fields: FieldMeta[],
  values: FormValues,
  mode: Mode,
  changed?: ReadonlySet<string>,
  truncated?: ReadonlySet<string>,
): { body: Record<string, JsonValue>; errors: Record<string, string> } {
  const body: Record<string, JsonValue> = {};
  const errors: Record<string, string> = {};
  for (const field of fields) {
    if (!isEditable(field, mode, truncated)) continue;
    if (changed !== undefined && !changed.has(field.name)) continue;
    const parsed = fromFormValue(field, values[field.name] ?? "", mode);
    if (parsed.kind === "error") errors[field.name] = parsed.message;
    else if (parsed.kind === "value") body[field.name] = parsed.value;
  }
  return { body, errors };
}

function isFile(value: FormValue | undefined): value is FileValue {
  return typeof value === "object" && !Array.isArray(value);
}
