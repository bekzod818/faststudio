import type { MetricData } from "@/api/contract.gen";

import { displayValue } from "./format";

const VALUE = "text-3xl font-semibold tabular-nums tracking-tight break-all";

/** One big number (or date). Decimal strings keep every digit. */
export function MetricWidget({ value }: { value: MetricData["value"] }) {
  if (value === null) {
    return (
      <p className={VALUE}>
        <span aria-hidden className="text-muted-foreground">
          —
        </span>
        <span className="sr-only">No value</span>
      </p>
    );
  }
  const shown = displayValue(value);
  return (
    <p className={VALUE}>
      {shown.dateTime === null ? (
        shown.text
      ) : (
        <time dateTime={shown.dateTime} title={shown.dateTime}>
          {shown.text}
        </time>
      )}
    </p>
  );
}
