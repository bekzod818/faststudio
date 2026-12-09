import { queryString } from "@/api/client";
import type { ModelMeta } from "@/api/contract.gen";
import { toExportParams, type ListQuery } from "@/features/list/query";

/** A file format of the export route. */
export type ExportFormat = ModelMeta["export_formats"][number];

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
