import { useQueryClient } from "@tanstack/react-query";
import { useMemo } from "react";

import type { FieldMeta } from "@/api/contract.gen";
import { seedChoiceLabel, useChoiceLabel } from "@/api/hooks";
import { Label } from "@/components/ui/label";
import { RelationPicker } from "@/features/form/RelationPicker";
import { useI18n } from "@/i18n/locale";

/**
 * A relation list filter (ADR-0032 §3): the form's searchable picker over
 * the field's choices endpoint, which view permission on the model serves
 * for a field in `list_filter`. A key restored from the URL is labelled with
 * one `?value=` lookup; while it loads, and when the server answers 404, the
 * picker shows the key itself, which the URL already holds.
 */
export function RelationFilter({
  identity,
  field,
  value,
  onChange,
}: {
  identity: string;
  field: FieldMeta;
  /** The applied key, `null` (no value), or "" when the filter is not set. */
  value: string;
  onChange: (value: string) => void;
}) {
  const { t } = useI18n();
  const queryClient = useQueryClient();
  const id = `filter-${field.name}`;
  const empty = t("common.empty");
  const lookup = useChoiceLabel(identity, field.name, value, value !== "" && value !== "null");
  const leading = useMemo(
    () => (field.nullable ? [{ value: "null", label: empty }] : []),
    [field.nullable, empty],
  );
  return (
    <div className="flex w-full flex-col gap-1 sm:w-56">
      <Label htmlFor={id}>{field.label}</Label>
      <RelationPicker
        id={id}
        label={field.label}
        identity={identity}
        field={field.name}
        value={value}
        initialLabel={value === "null" ? empty : lookup.data}
        nullable
        placeholder={t("common.all")}
        leading={leading}
        onChange={(next, label) => {
          if (next !== "" && next !== "null") {
            seedChoiceLabel(queryClient, identity, field.name, next, label);
          }
          onChange(next);
        }}
      />
    </div>
  );
}
