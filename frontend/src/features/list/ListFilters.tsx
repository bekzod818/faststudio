import { useRef } from "react";

import type { ModelMeta } from "@/api/contract.gen";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { NativeSelect } from "@/components/ui/native-select";
import { useI18n } from "@/i18n/locale";
import type { Translator } from "@/i18n/translate";

import type { Bounds } from "./filters";
import {
  activeFilterCount,
  filterValue,
  filterValues,
  rangeValue,
  shownFilters,
  type ListQuery,
  type SelectFilter,
} from "./query";
import { RangeFilter } from "./RangeFilter";
import { RelationFilter } from "./RelationFilter";

/**
 * The list's filters, in `list_filter` order: a select for boolean and
 * choice filters, a picker for relations, from/to inputs for ranges. Every
 * change goes to the URL (`onChange`), which owns the applied values.
 */
export function ListFilters({
  model,
  query,
  onChange,
}: {
  model: ModelMeta;
  query: ListQuery;
  onChange: (changes: Pick<ListQuery, "filters" | "ranges">) => void;
}) {
  const { t } = useI18n();
  const group = useRef<HTMLDivElement>(null);
  const filters = shownFilters(model);
  if (filters.length === 0) return null;

  const setValue = (name: string, value: string) => {
    const others = Object.entries(query.filters).filter(([other]) => other !== name);
    onChange({
      filters: Object.fromEntries(value === "" ? others : [...others, [name, value]]),
      ranges: query.ranges,
    });
  };
  const setRange = (name: string, bounds: Bounds) => {
    const others = Object.entries(query.ranges).filter(([other]) => other !== name);
    const empty = bounds.gte === undefined && bounds.lte === undefined;
    onChange({
      filters: query.filters,
      ranges: Object.fromEntries(empty ? others : [...others, [name, bounds]]),
    });
  };

  return (
    <div
      ref={group}
      role="group"
      aria-label={t("list.filters")}
      tabIndex={-1}
      className="flex flex-wrap items-end gap-3 rounded-md focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
    >
      {filters.map((filter) => {
        const field = model.fields.find((f) => f.name === filter.field);
        if (filter.kind === "relation") {
          if (field === undefined) return null;
          return (
            <RelationFilter
              key={filter.field}
              identity={model.identity}
              field={field}
              value={filterValue(query, filter.field)}
              onChange={(value) => {
                setValue(filter.field, value);
              }}
            />
          );
        }
        if (filter.kind !== "boolean" && filter.kind !== "choice") {
          if (field === undefined) return null;
          return (
            <RangeFilter
              key={filter.field}
              kind={filter.kind}
              field={field}
              bounds={rangeValue(query, filter.field)}
              onApply={(bounds) => {
                setRange(filter.field, bounds);
              }}
            />
          );
        }
        const id = `filter-${filter.field}`;
        return (
          <div key={filter.field} className="flex flex-col gap-1">
            <Label htmlFor={id}>{field?.label ?? filter.field}</Label>
            <NativeSelect
              id={id}
              value={filterValue(query, filter.field)}
              onChange={(event) => {
                setValue(filter.field, event.target.value);
              }}
            >
              <option value="">{t("common.all")}</option>
              {filterValues(model, filter.field).map((value) => (
                <option key={value} value={value}>
                  {filterLabel(filter.kind, filter.choices, value, t)}
                </option>
              ))}
            </NativeSelect>
          </div>
        );
      })}
      {activeFilterCount(query) > 0 && (
        <Button
          variant="ghost"
          onClick={() => {
            onChange({ filters: {}, ranges: {} });
            // The button goes away: keep the keyboard with the filters.
            group.current?.focus();
          }}
        >
          {t("list.clearAllFilters")}
        </Button>
      )}
    </div>
  );
}

function filterLabel(
  kind: SelectFilter["kind"],
  choices: { value: string; label: string }[],
  value: string,
  t: Translator["t"],
): string {
  if (value === "null") return t("common.empty");
  if (kind === "boolean") return value === "true" ? t("common.yes") : t("common.no");
  return choices.find((choice) => choice.value === value)?.label ?? value;
}
