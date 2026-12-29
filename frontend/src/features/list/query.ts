// List view state lives in the URL (shareable, survives reload, back button
// works). Everything read from the URL is validated against the model's
// metadata so a hand-edited link never produces a 400 from the server.

import type { QueryParams } from "@/api/client";
import type { FieldMeta, FilterMeta, ModelMeta } from "@/api/contract.gen";
import { hasForbiddenCharacters } from "@/lib/text";

import {
  BOUNDS,
  boundsInOrder,
  isRangeKind,
  validBound,
  validRelationValue,
  type Bound,
  type Bounds,
  type RangeKind,
} from "./filters";

export const MAX_SEARCH_LENGTH = 200;
export const MAX_ORDERING = 5;

export interface ListQuery {
  page: number;
  q: string;
  /** `field` or `-field`; empty means the model's default ordering. */
  ordering: string[];
  /**
   * Field name -> wire value of `filter[f]`: `true`/`false`, a choice value,
   * a relation's target key, or `null`.
   */
  filters: Record<string, string>;
  /** Field name -> bounds of `filter[f][gte]` / `filter[f][lte]` (ADR-0032). */
  ranges: Record<string, Bounds>;
}

// As the server (ADR-0032 §2): no brackets inside the name, an optional bound.
const FILTER_KEY = /^filter\[([^[\]]+)\](?:\[(gte|lte)\])?$/u;

/**
 * The last page whose OFFSET, `(page - 1) * pageSize`, is below `maxListOffset`;
 * the server refuses later pages. Same rule as `last_reachable_page` in
 * `faststudio/query/_params.py`.
 */
export function lastReachablePage(maxListOffset: number, pageSize: number): number {
  return Math.ceil(maxListOffset / pageSize);
}

function parsePage(raw: string | null, lastPage: number): number {
  if (raw === null || !/^[1-9][0-9]{0,8}$/u.test(raw)) return 1;
  return Math.min(Number(raw), lastPage);
}

/** Length in Unicode code points, as the server counts it. */
export function searchLength(q: string): number {
  // Each surrogate pair (one astral character) counts once.
  return q.replace(/[\uD800-\uDBFF][\uDC00-\uDFFF]/g, "_").length;
}

function parseSearch(raw: string | null, model: ModelMeta): string {
  if (raw === null || model.search_fields.length === 0) return "";
  const q = raw.trim();
  if (searchLength(q) > MAX_SEARCH_LENGTH || hasForbiddenCharacters(q)) return "";
  return q;
}

function parseOrdering(raw: string | null, model: ModelMeta): string[] {
  if (raw === null) return [];
  const seen = new Set<string>();
  const ordering: string[] = [];
  for (const part of raw.split(",")) {
    const field = part.startsWith("-") ? part.slice(1) : part;
    if (!model.sortable_fields.includes(field) || seen.has(field)) continue;
    seen.add(field);
    ordering.push(part);
    if (ordering.length === MAX_ORDERING) break;
  }
  return ordering;
}

/** A list filter this UI renders as a select: `boolean` or `choice`. */
export type SelectFilter = FilterMeta & { kind: "boolean" | "choice" };
/** A relation filter, rendered as a searchable picker of the target's records. */
export type RelationFilter = FilterMeta & { kind: "relation" };
/** A date, datetime or number range, rendered as from/to inputs. */
export type RangeFilter = FilterMeta & { kind: RangeKind };
export type ShownFilter = SelectFilter | RelationFilter | RangeFilter;

/**
 * Filters with a kind this UI renders. Other kinds (and kinds a newer server
 * adds) are skipped, as docs/api-contract.md "Forward compatibility" asks.
 */
export function selectFilters(model: ModelMeta): SelectFilter[] {
  return model.list_filter.filter(
    (f): f is SelectFilter => f.kind === "boolean" || f.kind === "choice",
  );
}

function fieldOf(model: ModelMeta, name: string): FieldMeta | undefined {
  return model.fields.find((f) => f.name === name);
}

/**
 * Every filter this UI renders, in `list_filter` order. A relation filter
 * whose target is not registered or not viewable (`target_identity` null)
 * has nothing to pick from and is left out, like a kind this UI does not know.
 */
export function shownFilters(model: ModelMeta): ShownFilter[] {
  return model.list_filter.filter((f): f is ShownFilter => {
    if (f.kind === "boolean" || f.kind === "choice") return true;
    const field = fieldOf(model, f.field);
    if (field === undefined) return false;
    if (f.kind === "relation") return field.relation?.target_identity != null;
    return isRangeKind(f.kind);
  });
}

/** Values the server accepts for a select filter, as strings. */
export function filterValues(model: ModelMeta, field: string): string[] {
  const filter = selectFilters(model).find((f) => f.field === field);
  if (filter === undefined) return [];
  const values =
    filter.kind === "boolean" ? ["true", "false"] : filter.choices.map((choice) => choice.value);
  const nullable = fieldOf(model, field)?.nullable ?? false;
  return nullable ? [...values, "null"] : values;
}

function parseFilters(
  search: URLSearchParams,
  model: ModelMeta,
): Pick<ListQuery, "filters" | "ranges"> {
  // No prototype: field names such as "constructor" must not hit Object.prototype.
  const filters = Object.create(null) as Record<string, string>;
  const ranges = Object.create(null) as Record<string, Bounds>;
  const shown = new Map(shownFilters(model).map((f) => [f.field, f]));
  for (const [key, value] of search) {
    const match = FILTER_KEY.exec(key);
    const filter = match?.[1] === undefined ? undefined : shown.get(match[1]);
    const field = filter === undefined ? undefined : fieldOf(model, filter.field);
    if (filter === undefined || field === undefined) continue;
    const bound = match?.[2] as Bound | undefined;
    if (isRangeKind(filter.kind)) {
      if (bound === undefined || !validBound(filter.kind, field, value)) continue;
      ranges[filter.field] = { ...ranges[filter.field], [bound]: value };
    } else if (bound !== undefined) {
      continue;
    } else if (filter.kind === "relation") {
      if (validRelationValue(field, value)) filters[filter.field] = value;
    } else if (filterValues(model, filter.field).includes(value)) {
      filters[filter.field] = value;
    }
  }
  // A from after its to would be refused by the server: drop the whole range.
  const ordered = Object.create(null) as Record<string, Bounds>;
  for (const [name, bounds] of Object.entries(ranges)) {
    const kind = shown.get(name)?.kind;
    if (kind !== undefined && isRangeKind(kind) && boundsInOrder(kind, bounds)) {
      ordered[name] = bounds;
    }
  }
  return { filters, ranges: ordered };
}

export function parseListQuery(
  search: URLSearchParams,
  model: ModelMeta,
  maxListOffset: number,
): ListQuery {
  // Lists use the model's page size (the SPA never sends `page_size`).
  return {
    page: parsePage(search.get("page"), lastReachablePage(maxListOffset, model.page_size)),
    q: parseSearch(search.get("q"), model),
    ordering: parseOrdering(search.get("ordering"), model),
    ...parseFilters(search, model),
  };
}

/** URL search params for `query`, leaving out defaults. */
export function toSearchParams(query: ListQuery): URLSearchParams {
  const search = new URLSearchParams();
  if (query.page > 1) search.set("page", String(query.page));
  if (query.q !== "") search.set("q", query.q);
  if (query.ordering.length > 0) search.set("ordering", query.ordering.join(","));
  for (const [key, value] of filterParams(query)) search.set(key, value);
  return search;
}

/** `filter[...]` parameters of a query, equality filters first, then range bounds. */
function filterParams(query: ListQuery): [string, string][] {
  const params: [string, string][] = Object.entries(query.filters).map(([field, value]) => [
    `filter[${field}]`,
    value,
  ]);
  for (const [field, bounds] of Object.entries(query.ranges)) {
    for (const bound of BOUNDS) {
      const value = bounds[bound];
      if (value !== undefined) params.push([`filter[${field}][${bound}]`, value]);
    }
  }
  return params;
}

/** How many filters are applied (a range counts once). */
export function activeFilterCount(query: ListQuery): number {
  return Object.keys(query.filters).length + Object.keys(query.ranges).length;
}

/** The applied bounds of a range filter (empty when it is not set). */
export function rangeValue(query: ListQuery, field: string): Bounds {
  return Object.hasOwn(query.ranges, field) ? (query.ranges[field] ?? {}) : {};
}

/** Parameters for `GET /models/{identity}/items`. */
export function toApiParams(query: ListQuery): QueryParams {
  const params: QueryParams = { page: query.page };
  if (query.q !== "") params.q = query.q;
  if (query.ordering.length > 0) params.ordering = query.ordering.join(",");
  for (const [key, value] of filterParams(query)) params[key] = value;
  return params;
}

/** The applied value of a filter, or "" when it is not set. */
export function filterValue(query: ListQuery, field: string): string {
  return Object.hasOwn(query.filters, field) ? (query.filters[field] ?? "") : "";
}

/**
 * Clicking a column header: ascending, then descending, then back to the
 * default. Works from the ordering actually applied, so the first click on
 * the default sort column changes the view, and never produces an explicit
 * copy of the default.
 */
export function nextOrdering(ordering: string[], field: string, defaults: string[]): string[] {
  const current = (ordering.length > 0 ? ordering : defaults)[0];
  let next: string[];
  if (current === field) next = [`-${field}`];
  else if (current === `-${field}`) next = ordering.length === 0 ? [field] : [];
  else next = [field];
  const isDefault =
    next.length === defaults.length && next.every((part, i) => part === defaults[i]);
  return isDefault ? [] : next;
}

/** The ordering actually applied by the server. */
export function effectiveOrdering(ordering: string[], model: ModelMeta): string[] {
  return ordering.length > 0 ? ordering : model.ordering;
}
