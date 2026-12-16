import { useMemo } from "react";
import { Link } from "react-router-dom";

import type { FieldMeta, Row, WidgetMeta } from "@/api/contract.gen";
import { useMeta } from "@/api/hooks";
import { CellValue } from "@/features/list/cells";
import { isNumeric } from "@/features/list/fields";
import { routes } from "@/features/model/routes";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { useI18n } from "@/i18n/locale";
import { cn } from "@/lib/utils";

/** The widget's columns, as the model's field metadata, in the widget's order. */
function useColumns(widget: WidgetMeta): FieldMeta[] {
  const meta = useMeta();
  return useMemo(() => {
    const model = meta.data?.models.find((m) => m.identity === widget.identity);
    if (model === undefined) return [];
    const byName = new Map(model.fields.map((field) => [field.name, field]));
    return (widget.fields ?? model.list_display)
      .map((name) => byName.get(name))
      .filter((field): field is FieldMeta => field !== undefined);
  }, [meta.data, widget.fields, widget.identity]);
}

/** A compact list of records; the first column opens the record, as in the list. */
export function RecordsWidget({ widget, rows }: { widget: WidgetMeta; rows: readonly Row[] }) {
  const columns = useColumns(widget);
  const { t } = useI18n();
  if (rows.length === 0) {
    return <p className="text-sm text-muted-foreground">{t("dashboard.noRecords")}</p>;
  }
  return (
    <Table>
      <caption className="sr-only">{widget.title}</caption>
      <TableHeader>
        <TableRow>
          {columns.map((field) => (
            <TableHead key={field.name} className={cn(isNumeric(field) && "text-right")}>
              {field.label}
            </TableHead>
          ))}
        </TableRow>
      </TableHeader>
      <TableBody>
        {rows.map((row) => (
          <TableRow key={row.pk}>
            {columns.map((field, index) => (
              <TableCell key={field.name} className={cn(isNumeric(field) && "text-right")}>
                {index === 0 ? (
                  <Link
                    to={routes.record(widget.identity, row.pk)}
                    className="font-medium text-primary underline-offset-4 hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                  >
                    <CellValue field={field} row={row} />
                  </Link>
                ) : (
                  <CellValue field={field} row={row} identity={widget.identity} />
                )}
              </TableCell>
            ))}
          </TableRow>
        ))}
      </TableBody>
    </Table>
  );
}
