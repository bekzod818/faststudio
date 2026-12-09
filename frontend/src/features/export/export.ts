import { queryString } from "@/api/client";
import { toExportParams, type ListQuery } from "@/features/list/query";

/** The download link of an export of the current view (search, filters, ordering). */
export function exportUrl(
  apiUrl: string,
  identity: string,
  query: ListQuery,
  format: string,
): string {
  const params = queryString(toExportParams(query, format));
  return `${apiUrl}/models/${encodeURIComponent(identity)}/export${params}`;
}
