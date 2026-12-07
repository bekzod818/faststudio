import type { ModelMeta, Row } from "@/api/contract.gen";

function text(value: unknown): string {
  if (typeof value === "string") return value;
  if (typeof value === "number" || typeof value === "boolean") return String(value);
  return value === null || value === undefined ? "" : JSON.stringify(value);
}

/**
 * A record's heading: the model name and its key.
 *
 * A composite key (ADR-0020) is shown part by part with each column's label,
 * using relation labels where there are some; until the record loads, and for
 * single keys, the key string is shown as is.
 */
export function recordTitle(model: ModelMeta, pk: string, row?: Row): string {
  if (model.pk_fields.length < 2 || row === undefined) return `${model.name} ${pk}`;
  const parts = model.pk_fields.map((name) => {
    const label = model.fields.find((field) => field.name === name)?.label ?? name;
    return `${label}: ${row.labels[name] ?? text(row.data[name])}`;
  });
  return `${model.name} (${parts.join(", ")})`;
}
