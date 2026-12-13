import type { ChartData, WidgetMeta } from "@/api/contract.gen";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";

import { displayPointValue, pointLabel } from "./chart";

/** The chart's data as a real table: the same points, exact values. */
export function ChartTable({ widget, data }: { widget: WidgetMeta; data: ChartData }) {
  return (
    <Table>
      <caption className="sr-only">{widget.title}</caption>
      <TableHeader>
        <TableRow>
          <TableHead scope="col">{widget.group_label ?? "Group"}</TableHead>
          <TableHead scope="col" className="text-right">
            {widget.value_label ?? "Count"}
          </TableHead>
        </TableRow>
      </TableHeader>
      <TableBody>
        {data.points.map((point, index) => {
          const value = displayPointValue(point.value);
          return (
            <TableRow key={index} className={point.other ? "italic" : undefined}>
              <TableCell>{pointLabel(point, widget.bucket)}</TableCell>
              <TableCell className="text-right tabular-nums">
                {value ?? (
                  <>
                    <span aria-hidden className="text-muted-foreground">
                      —
                    </span>
                    <span className="sr-only">No value</span>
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
