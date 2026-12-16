// Helpers for file and image fields (ADR-0023).
import { translate } from "@/i18n/locale";
import type { Translator } from "@/i18n/translate";

/** `1.5 MB`, `200 KB`, `12 bytes`, in the active locale. */
export function formatBytes(bytes: number, { t, locale }: Translator = translate()): string {
  const number = new Intl.NumberFormat(locale, { maximumFractionDigits: 1, useGrouping: false });
  if (bytes >= 1024 * 1024) {
    return t("form.file.megabytes", { size: number.format(bytes / 1024 / 1024) });
  }
  if (bytes >= 1024)
    return t("form.file.kilobytes", { size: number.format(Math.round(bytes / 1024)) });
  return t("form.file.bytes", { size: number.format(bytes) });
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
