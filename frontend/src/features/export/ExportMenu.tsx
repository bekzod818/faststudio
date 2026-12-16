import { Download } from "lucide-react";

import type { ModelMeta } from "@/api/contract.gen";
import { useMeta } from "@/api/hooks";
import { Button } from "@/components/ui/button";
import { useI18n } from "@/i18n/locale";
import { useConfig } from "@/lib/config-context";
import { inSentence } from "@/features/model/routes";
import type { ListQuery } from "@/features/list/query";

import { exportUrl, type ExportFormat } from "./export";

const FORMAT_LABELS: Record<ExportFormat, string> = { csv: "CSV", xlsx: "Excel" };

/**
 * Export buttons for the list page (ADR-0022 §4).
 *
 * Shown only for the formats `/meta` lists. Each is a plain download link, so
 * the browser streams the file and the CSP needs no `blob:`. The row cap is
 * checked against the list's total first, so the expected refusal is a
 * message here, not a downloaded error.
 */
export function ExportMenu({
  model,
  query,
  total,
}: {
  model: ModelMeta;
  query: ListQuery;
  /** The list's total for this view; undefined while it loads. */
  total: number | undefined;
}) {
  const { apiUrl } = useConfig();
  const { t, locale } = useI18n();
  const maxRows = useMeta().data?.max_export_rows;
  if (model.export_formats.length === 0 || maxRows === undefined) return null;
  const tooMany = total !== undefined && total > maxRows;
  const empty = total === 0;
  const ready = total !== undefined && !tooMany && !empty;
  const noteId = `export-note-${model.identity}`;
  return (
    <div className="flex flex-col items-end gap-1">
      <div
        role="group"
        aria-label={t("exports.group", { name: inSentence(model.name_plural) })}
        className="flex gap-2"
      >
        {model.export_formats.map((format) =>
          ready ? (
            <Button key={format} variant="outline" asChild>
              <a href={exportUrl(apiUrl, model.identity, query, format)} download>
                <Download aria-hidden className="size-4" />
                {t("exports.button", { format: FORMAT_LABELS[format] })}
              </a>
            </Button>
          ) : (
            // aria-disabled, not disabled: the button stays focusable, so keyboard
            // and screen reader users reach it and hear why it does nothing.
            <Button
              key={format}
              type="button"
              variant="outline"
              aria-disabled="true"
              aria-describedby={tooMany || empty ? noteId : undefined}
              className="cursor-not-allowed opacity-50"
              onClick={(event) => {
                event.preventDefault();
              }}
            >
              <Download aria-hidden className="size-4" />
              {t("exports.button", { format: FORMAT_LABELS[format] })}
            </Button>
          ),
        )}
      </div>
      {tooMany && (
        <p id={noteId} className="text-sm text-muted-foreground">
          {t("exports.tooMany", { count: maxRows.toLocaleString(locale) })}
        </p>
      )}
      {empty && (
        <p id={noteId} className="text-sm text-muted-foreground">
          {t("exports.nothing")}
        </p>
      )}
    </div>
  );
}
