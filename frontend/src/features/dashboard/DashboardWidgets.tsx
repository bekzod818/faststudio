import type { WidgetMeta } from "@/api/contract.gen";
import { cn } from "@/lib/utils";

import { WidgetCard } from "./WidgetCard";

/**
 * The dashboard's widgets, in declaration order (ADR-0024 §8). Metrics take
 * one column of the grid; tables and charts two.
 */
export function DashboardWidgets({ widgets }: { widgets: readonly WidgetMeta[] }) {
  return (
    <div className="mb-8 grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
      {widgets.map((widget) => (
        <WidgetCard
          key={widget.id}
          widget={widget}
          className={cn(widget.kind !== "metric" && "sm:col-span-2")}
        />
      ))}
    </div>
  );
}
