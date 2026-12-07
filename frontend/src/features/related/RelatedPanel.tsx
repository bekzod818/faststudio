import { Plus } from "lucide-react";
import { useMemo, useState } from "react";
import { Link } from "react-router-dom";

import { isForbidden } from "@/api/errors";
import type { FieldMeta, ModelMeta, RelatedMeta } from "@/api/contract.gen";
import { useList } from "@/api/hooks";
import { Button } from "@/components/ui/button";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { CellValue } from "@/features/list/cells";
import { isNumeric } from "@/features/list/fields";
import { Pagination } from "@/features/list/Pagination";
import { lastReachablePage } from "@/features/list/query";
import { SearchBox } from "@/features/list/SearchBox";
import { inSentence, routes } from "@/features/model/routes";
import { useConfig } from "@/lib/config-context";
import { cn } from "@/lib/utils";

import { createChildPath, FROM_PANEL, PANEL_PAGE_SIZE, relatedTo } from "./related";

/**
 * The children of one record (ADR-0021 §5): a compact page of the child's
 * own list, filtered to this parent by the server. Rows open the child's
 * record page, where it is edited or deleted with every check of the child.
 */
export function RelatedPanel({
  parent,
  parentKey,
  panel,
  child,
}: {
  parent: ModelMeta;
  parentKey: string;
  panel: RelatedMeta;
  child: ModelMeta;
}) {
  const { maxListOffset } = useConfig();
  const [page, setPage] = useState(1);
  const [q, setQ] = useState("");
  const params = useMemo(
    () => ({
      related_to: relatedTo(parent, panel),
      parent: parentKey,
      page,
      page_size: PANEL_PAGE_SIZE,
      q: q === "" ? undefined : q,
    }),
    [parent, panel, parentKey, page, q],
  );
  const list = useList(child.identity, params);
  // Children removed elsewhere can leave this page empty: go to the last one.
  const data = list.isPlaceholderData ? undefined : list.data;
  if (data !== undefined && data.items.length === 0 && data.total > 0) {
    const target = Math.min(
      lastReachablePage(maxListOffset, PANEL_PAGE_SIZE),
      Math.max(1, Math.ceil(data.total / PANEL_PAGE_SIZE)),
    );
    // Only ever backwards: a page that stays empty (count and rows read apart)
    // must not loop.
    if (target < page) setPage(target);
  }
  const plural = inSentence(child.name_plural);
  const headingId = `related-${panel.name}`;
  const fields = useMemo(() => {
    const byName = new Map(child.fields.map((field) => [field.name, field]));
    const shown = child.list_display
      .map((name) => byName.get(name))
      .filter((field): field is FieldMeta => field !== undefined);
    // The FK column always names this parent; drop it unless it is all there is.
    const others = shown.filter((field) => field.name !== panel.fk_field);
    return others.length > 0 ? others : shown;
  }, [child, panel.fk_field]);

  return (
    <section
      aria-labelledby={headingId}
      className="flex flex-col gap-3 border-t border-border pt-4"
    >
      <header className="flex flex-wrap items-baseline justify-between gap-2">
        <div className="flex items-baseline gap-3">
          <h2 id={headingId} className="text-lg font-semibold">
            {panel.label}
          </h2>
          {list.data !== undefined && (
            <p className="text-sm text-muted-foreground">
              {list.data.total} {list.data.total === 1 ? "record" : "records"}
            </p>
          )}
        </div>
        {child.permissions.create && (
          <Button asChild variant="outline" size="sm">
            <Link
              to={createChildPath(routes.create(child.identity), parent, panel, parentKey)}
              state={FROM_PANEL}
            >
              <Plus aria-hidden className="size-4" />
              Add {inSentence(child.name)}
            </Link>
          </Button>
        )}
      </header>
      {child.search_fields.length > 0 && (
        <SearchBox
          label={`Search ${plural}`}
          value={q}
          onSearch={(text) => {
            setQ(text);
            setPage(1);
          }}
        />
      )}
      {list.isPending ? (
        <p role="status" className="text-sm text-muted-foreground">
          Loading {plural}…
        </p>
      ) : list.isError && list.data === undefined ? (
        <div role="alert" className="flex items-center gap-2 text-sm">
          {isForbidden(list.error) ? (
            <span>You cannot view these {plural}.</span>
          ) : (
            <>
              <span>Could not load {plural}.</span>
              <Button variant="ghost" size="sm" onClick={() => void list.refetch()}>
                Try again
              </Button>
            </>
          )}
        </div>
      ) : list.data.items.length === 0 ? (
        list.data.total > 0 ? (
          // Rows changed between the count and the page: offer a way back.
          <div className="flex items-center gap-2 text-sm text-muted-foreground">
            <span>This page is empty.</span>
            <Button
              variant="ghost"
              size="sm"
              onClick={() => {
                if (page === 1) void list.refetch();
                else setPage(1);
              }}
            >
              {page === 1 ? "Reload" : "First page"}
            </Button>
          </div>
        ) : (
          <p className="text-sm text-muted-foreground">
            {q === "" ? `No ${plural} yet.` : `No ${plural} match this search.`}
          </p>
        )
      ) : (
        <>
          <Table
            aria-labelledby={headingId}
            aria-busy={list.isFetching}
            className={cn(list.isPlaceholderData && "opacity-60")}
          >
            <TableHeader>
              <TableRow>
                {fields.map((field) => (
                  <TableHead key={field.name} className={cn(isNumeric(field) && "text-right")}>
                    {field.label}
                  </TableHead>
                ))}
              </TableRow>
            </TableHeader>
            <TableBody>
              {list.data.items.map((row) => (
                <TableRow key={row.pk}>
                  {fields.map((field, index) => (
                    <TableCell
                      key={field.name}
                      className={cn(isNumeric(field) && "text-right tabular-nums")}
                    >
                      {index === 0 ? (
                        <Link
                          to={routes.record(child.identity, row.pk)}
                          className="font-medium text-primary underline-offset-4 hover:underline"
                        >
                          <CellValue field={field} row={row} />
                        </Link>
                      ) : (
                        <CellValue field={field} row={row} />
                      )}
                    </TableCell>
                  ))}
                </TableRow>
              ))}
            </TableBody>
          </Table>
          <Pagination
            page={page}
            pageSize={list.data.page_size}
            total={list.data.total}
            shownFrom={(list.data.page - 1) * list.data.page_size + 1}
            shown={list.data.items.length}
            lastPage={lastReachablePage(maxListOffset, PANEL_PAGE_SIZE)}
            onPage={setPage}
            label={`${panel.label} pages`}
          />
        </>
      )}
    </section>
  );
}
