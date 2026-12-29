import { tableFeatures, useTable, type ColumnDef } from "@tanstack/react-table";
import { ArrowDown, ArrowUp, ArrowUpDown, Plus } from "lucide-react";
import { useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";

import { ApiError } from "@/api/client";
import { isForbidden } from "@/api/errors";
import type { FieldMeta, ModelMeta, Row } from "@/api/contract.gen";
import { useList, useMeta } from "@/api/hooks";
import { PageHeading } from "@/app/PageHeading";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { NativeSelect } from "@/components/ui/native-select";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { useConfig } from "@/lib/config-context";
import { cn } from "@/lib/utils";
import { ActionBar } from "@/features/actions/ActionBar";
import { bulkActions } from "@/features/actions/actions";
import { ExportMenu } from "@/features/export/ExportMenu";
import { useActionRunner } from "@/features/actions/useActionRunner";
import { ModelGate } from "@/features/model/ModelGate";
import { isProtectedAccount } from "@/features/record/account";
import { ProtectedBadge } from "@/features/record/ProtectedBadge";
import { inSentence, routes } from "@/features/model/routes";
import { useI18n } from "@/i18n/locale";
import type { Translator } from "@/i18n/translate";
import { NoAccessPage } from "@/pages/NoAccessPage";

import { CellValue } from "./cells";
import { EmptyState } from "./EmptyState";
import { isNumeric } from "./fields";
import { Pagination } from "./Pagination";
import {
  effectiveOrdering,
  filterValue,
  filterValues,
  lastReachablePage,
  nextOrdering,
  parseListQuery,
  selectFilters,
  toApiParams,
  toSearchParams,
  type ListQuery,
  type SelectFilter,
} from "./query";
import { SearchBox } from "./SearchBox";

// Sorting and pagination happen on the server: the table only needs its core
// row model. Module scope keeps features and the empty fallback stable.
const features = tableFeatures({});
const NO_ROWS: Row[] = [];

/** Route element for `/models/:identity`. */
export function ModelListRoute() {
  // Keyed: switching models resets local state such as the search box.
  return <ModelGate>{(model) => <ListPage key={model.identity} model={model} />}</ModelGate>;
}

export function ListPage({ model }: { model: ModelMeta }) {
  const [searchParams, setSearchParams] = useSearchParams();
  const { maxListOffset } = useConfig();
  const { t, plural: pluralText } = useI18n();
  const query = useMemo(
    () => parseListQuery(searchParams, model, maxListOffset),
    [searchParams, model, maxListOffset],
  );
  const params = useMemo(() => toApiParams(query), [query]);
  const list = useList(model.identity, params);
  const actions = useMemo(() => bulkActions(model), [model]);
  const actionLimit = useMeta().data?.max_action_keys ?? 0;
  // Selection belongs to one view (query, page): any change starts it afresh.
  const view = JSON.stringify(params);
  const [selection, setSelection] = useState<{ view: string; pks: ReadonlySet<string> }>({
    view,
    pks: new Set(),
  });
  if (selection.view !== view) setSelection({ view, pks: new Set() });
  const clearSelection = () => {
    setSelection({ view, pks: new Set() });
  };
  const runner = useActionRunner(model, clearSelection);
  const plural = inSentence(model.name_plural);
  // The server serves pages while (page - 1) * page_size < max_list_offset.
  const pageSize = list.data?.page_size ?? model.page_size;
  const lastPage = lastReachablePage(maxListOffset, pageSize);
  const reachableRows = lastPage * pageSize;

  const update = (changes: Partial<ListQuery>, options: { replace?: boolean } = {}) => {
    // Any change other than the page itself starts again from page 1.
    const next: ListQuery = { ...query, page: 1, ...changes };
    setSearchParams(toSearchParams(next), { replace: options.replace ?? false });
  };

  const fields = useMemo(() => {
    const byName = new Map(model.fields.map((field) => [field.name, field]));
    return model.list_display
      .map((name) => byName.get(name))
      .filter((field): field is FieldMeta => field !== undefined);
  }, [model]);

  const columns = useMemo<ColumnDef<typeof features, Row>[]>(
    () =>
      fields.map((field, index) => ({
        id: field.name,
        header: field.label,
        // The first column opens the record; it also marks a protected account.
        cell: ({ row }) =>
          index === 0 ? (
            <span className="inline-flex flex-wrap items-center gap-2">
              <Link
                to={routes.record(model.identity, row.original.pk)}
                className="font-medium text-primary underline-offset-4 hover:underline"
              >
                <CellValue field={field} row={row.original} />
              </Link>
              {isProtectedAccount(row.original) && <ProtectedBadge />}
            </span>
          ) : (
            <CellValue field={field} row={row.original} identity={model.identity} />
          ),
      })),
    [fields, model.identity],
  );

  const table = useTable({
    features,
    columns,
    data: list.data?.items ?? NO_ROWS,
    getRowId: (row) => row.pk,
  });

  const fieldByName = useMemo(() => new Map(fields.map((f) => [f.name, f])), [fields]);
  const selectable = actions.length > 0 && actionLimit > 0;
  // Only rows shown on this page can be selected (ADR-0015), in page order;
  // never a protected account (ADR-0031 §2: delete_selected is refused whole).
  const pagePks = list.isPlaceholderData
    ? []
    : (list.data?.items.filter((item) => !isProtectedAccount(item)).map((item) => item.pk) ?? []);
  const selected = selection.view === view ? pagePks.filter((pk) => selection.pks.has(pk)) : [];
  const selectableCount = Math.min(pagePks.length, actionLimit);
  const toggleRow = (pk: string, checked: boolean) => {
    const next = new Set(selected);
    if (checked) next.add(pk);
    else next.delete(pk);
    setSelection({ view, pks: next });
  };
  const togglePage = () => {
    setSelection({
      view,
      pks: new Set(selected.length > 0 ? [] : pagePks.slice(0, actionLimit)),
    });
  };
  const [sortKey] = effectiveOrdering(query.ordering, model);
  const filtered = query.q !== "" || Object.keys(query.filters).length > 0;

  return (
    <section className="flex flex-col gap-4">
      <header className="flex flex-wrap items-baseline justify-between gap-2">
        <div className="flex items-baseline gap-3">
          <PageHeading>{model.name_plural}</PageHeading>
          {list.data !== undefined && (
            <p className="text-sm text-muted-foreground">
              {pluralText("common.records", list.data.total)}
            </p>
          )}
        </div>
        <div className="flex flex-wrap items-start gap-2">
          <ExportMenu
            model={model}
            query={query}
            total={list.isPlaceholderData ? undefined : list.data?.total}
          />
          {model.permissions.create && (
            <Button asChild>
              <Link to={routes.create(model.identity)}>
                <Plus aria-hidden className="size-4" />
                {t("common.add", { name: inSentence(model.name) })}
              </Link>
            </Button>
          )}
        </div>
      </header>

      <div className="flex flex-wrap items-end gap-3">
        {model.search_fields.length > 0 && (
          <SearchBox
            label={t("common.search", { name: plural })}
            value={query.q}
            onSearch={(q) => {
              // Starting a search adds a history entry (Back undoes it);
              // refining one replaces it, so typing doesn't flood history.
              update({ q }, { replace: query.q !== "" });
            }}
          />
        )}
        {selectFilters(model).map((filter) => {
          const field = model.fields.find((f) => f.name === filter.field);
          const id = `filter-${filter.field}`;
          return (
            <div key={filter.field} className="flex flex-col gap-1">
              <Label htmlFor={id}>{field?.label ?? filter.field}</Label>
              <NativeSelect
                id={id}
                value={filterValue(query, filter.field)}
                onChange={(event) => {
                  const value = event.target.value;
                  const others = Object.entries(query.filters).filter(
                    ([name]) => name !== filter.field,
                  );
                  update({
                    filters: Object.fromEntries(
                      value === "" ? others : [...others, [filter.field, value]],
                    ),
                  });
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
      </div>

      {runner.dialog}

      {list.isPending ? (
        <p role="status" className="text-muted-foreground">
          {t("list.loading", { name: plural })}
        </p>
      ) : list.isError &&
        list.data === undefined &&
        query.page > 1 &&
        list.error instanceof ApiError &&
        list.error.code === "invalid_query" ? (
        // The URL's other parameters are validated against /meta, so a refused
        // later page is the offset cap (a stale tab or a hand-edited link).
        <div role="alert" className="flex flex-col items-start gap-2">
          <p>{t("list.tooFar")}</p>
          <Button
            variant="outline"
            size="sm"
            onClick={() => {
              update({ page: 1 });
            }}
          >
            {t("common.goToFirstPage")}
          </Button>
        </div>
      ) : list.isError && isForbidden(list.error) ? (
        <NoAccessPage />
      ) : list.isError && list.data === undefined ? (
        <div role="alert" className="flex flex-col items-start gap-2">
          <p>{t("list.loadFailed", { name: plural })}</p>
          <div className="flex gap-2">
            <Button variant="outline" size="sm" onClick={() => void list.refetch()}>
              {t("common.tryAgain")}
            </Button>
            {list.error instanceof ApiError && list.error.code === "invalid_query" && (
              <Button
                variant="ghost"
                size="sm"
                onClick={() => {
                  setSearchParams({});
                }}
              >
                {t("list.resetView")}
              </Button>
            )}
          </div>
        </div>
      ) : (
        <>
          {selectable && (
            <ActionBar
              model={model}
              actions={actions}
              selected={selected}
              limit={actionLimit}
              runner={runner}
              onClear={clearSelection}
            />
          )}
          {list.isError && (
            <div
              role="alert"
              className="flex items-center gap-2 rounded-md border border-destructive px-3 py-2 text-sm"
            >
              <span>{t("list.refreshFailed", { name: plural })}</span>
              <Button variant="ghost" size="sm" onClick={() => void list.refetch()}>
                {t("common.tryAgain")}
              </Button>
            </div>
          )}
          <Table
            aria-label={model.name_plural}
            aria-busy={list.isFetching}
            className={cn(list.isPlaceholderData && "opacity-60")}
          >
            <TableHeader>
              {table.getHeaderGroups().map((group) => (
                <TableRow key={group.id}>
                  {selectable && (
                    <TableHead className="w-10">
                      <input
                        type="checkbox"
                        aria-label={
                          selectableCount < pagePks.length
                            ? t("list.selectFirst", { count: selectableCount, name: plural })
                            : t("list.selectPage", { name: plural })
                        }
                        className="size-4 align-middle accent-primary"
                        checked={selected.length > 0 && selected.length === selectableCount}
                        ref={(element) => {
                          if (element !== null) {
                            element.indeterminate =
                              selected.length > 0 && selected.length < selectableCount;
                          }
                        }}
                        disabled={selectableCount === 0 || runner.running}
                        onChange={togglePage}
                      />
                    </TableHead>
                  )}
                  {group.headers.map((header) => {
                    const field = fieldByName.get(header.column.id);
                    const sortable = model.sortable_fields.includes(header.column.id);
                    const direction =
                      sortKey === header.column.id
                        ? "ascending"
                        : sortKey === `-${header.column.id}`
                          ? "descending"
                          : undefined;
                    const label = <table.FlexRender header={header} />;
                    return (
                      <TableHead
                        key={header.id}
                        aria-sort={sortable ? (direction ?? "none") : undefined}
                        className={cn(field && isNumeric(field) && "text-right")}
                      >
                        {sortable ? (
                          <button
                            type="button"
                            className="inline-flex items-center gap-1 rounded-sm hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                            onClick={() => {
                              update({
                                ordering: nextOrdering(
                                  query.ordering,
                                  header.column.id,
                                  model.ordering,
                                ),
                              });
                            }}
                          >
                            {label}
                            <SortIcon direction={direction} />
                          </button>
                        ) : (
                          label
                        )}
                      </TableHead>
                    );
                  })}
                </TableRow>
              ))}
            </TableHeader>
            <TableBody>
              {table.getRowModel().rows.map((row) => (
                <TableRow key={row.id}>
                  {selectable && (
                    <TableCell className="w-10">
                      {!isProtectedAccount(row.original) && (
                        <input
                          type="checkbox"
                          aria-label={t("list.selectRow", {
                            name: inSentence(model.name),
                            id: row.id,
                          })}
                          className="size-4 align-middle accent-primary"
                          checked={selected.includes(row.id)}
                          disabled={
                            runner.running ||
                            list.isPlaceholderData ||
                            (!selected.includes(row.id) && selected.length >= actionLimit)
                          }
                          onChange={(event) => {
                            toggleRow(row.id, event.target.checked);
                          }}
                        />
                      )}
                    </TableCell>
                  )}
                  {row.getAllCells().map((cell) => {
                    const field = fieldByName.get(cell.column.id);
                    return (
                      <TableCell
                        key={cell.id}
                        className={cn(field && isNumeric(field) && "text-right tabular-nums")}
                      >
                        <table.FlexRender cell={cell} />
                      </TableCell>
                    );
                  })}
                </TableRow>
              ))}
            </TableBody>
          </Table>
          {list.data.items.length === 0 ? (
            <EmptyState
              total={list.data.total}
              filtered={filtered}
              plural={plural}
              onClear={() => {
                setSearchParams({});
              }}
              onFirstPage={() => {
                update({ page: 1 });
              }}
            />
          ) : (
            <>
              <Pagination
                page={query.page}
                pageSize={list.data.page_size}
                total={list.data.total}
                shownFrom={(list.data.page - 1) * list.data.page_size + 1}
                shown={list.data.items.length}
                lastPage={lastPage}
                onPage={(page) => {
                  update({ page });
                }}
              />
              {list.data.total > reachableRows && (
                <p className="text-sm text-muted-foreground">
                  {t("list.cappedPages", { count: reachableRows, name: plural })}
                </p>
              )}
            </>
          )}
        </>
      )}
    </section>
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

function SortIcon({ direction }: { direction: "ascending" | "descending" | undefined }) {
  if (direction === "ascending") return <ArrowUp aria-hidden className="size-3.5" />;
  if (direction === "descending") return <ArrowDown aria-hidden className="size-3.5" />;
  return <ArrowUpDown aria-hidden className="size-3.5 opacity-40" />;
}
