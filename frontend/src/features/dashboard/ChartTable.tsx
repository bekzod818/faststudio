import type { ChartData, WidgetMeta } from "@/api/contract.gen";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { useI18n } from "@/i18n/locale";

import { displayPointValue, pointLabel } from "./chart";

/** The chart's data as a real table: the same points, exact values. */
export function ChartTable({ widget, data }: { widget: WidgetMeta; data: ChartData }) {
  const i18n = useI18n();
  const { t } = i18n;
  return (
    <Table>
      <caption className="sr-only">{widget.title}</caption>
      <TableHeader>
        <TableRow>
          <TableHead scope="col">{widget.group_label ?? t("dashboard.group")}</TableHead>
          <TableHead scope="col" className="text-right">
            {widget.value_label ?? t("dashboard.count")}
          </TableHead>
        </TableRow>
      </TableHeader>
      <TableBody>
        {data.points.map((point, index) => {
          const value = displayPointValue(point.value, i18n);
          return (
            <TableRow key={index} className={point.other ? "italic" : undefined}>
              <TableCell>{pointLabel(point, widget.bucket, i18n)}</TableCell>
              <TableCell className="text-right tabular-nums">
                {value ?? (
                  <>
                    <span aria-hidden className="text-muted-foreground">
                      —
                    </span>
                    <span className="sr-only">{t("common.noValue")}</span>
                  </>
                )}
              </TableCell>
            </TableRow>
          );
        })}
      </TableBody>
    </Table>
  );
}
