import { queryString, type QueryParams } from "@/api/client";
import type { ModelMeta } from "@/api/contract.gen";
import { toApiParams, type ListQuery } from "@/features/list/query";

/** A file format of the export route. */
export type ExportFormat = ModelMeta["export_formats"][number];

/** The export route's parameters for this view: the list's, without the page (ADR-0022). */
export function toExportParams(query: ListQuery, format: ExportFormat): QueryParams {
  const params: QueryParams = { format, ...toApiParams(query) };
  delete params.page;
  return params;
}

/** The download link of an export of the current view (search, filters, ordering). */
export function exportUrl(
  apiUrl: string,
  identity: string,
  query: ListQuery,
  format: ExportFormat,
): string {
  const params = queryString(toExportParams(query, format));
  return `${apiUrl}/models/${encodeURIComponent(identity)}/export${params}`;
}
