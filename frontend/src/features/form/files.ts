// Helpers for file and image fields (ADR-0023).

/** `1.5 MB`, `200 KB`, `12 bytes`. */
export function formatBytes(bytes: number): string {
  if (bytes >= 1024 * 1024) return `${String(Math.round((bytes / 1024 / 1024) * 10) / 10)} MB`;
  if (bytes >= 1024) return `${String(Math.round(bytes / 1024))} KB`;
  return `${String(bytes)} bytes`;
}

/** The URL of a record's stored file (`inline` shows a raster image in the page). */
export function fileUrl(
  apiUrl: string,
  identity: string,
  pk: string,
  field: string,
  inline = false,
): string {
  const path = `/models/${encodeURIComponent(identity)}/items/${encodeURIComponent(pk)}/files/${encodeURIComponent(field)}`;
  return `${apiUrl}${path}${inline ? "?inline=1" : ""}`;
}
