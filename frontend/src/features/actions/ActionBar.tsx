import { Play } from "lucide-react";
import { useId, useState } from "react";

import type { ActionMeta, ModelMeta } from "@/api/contract.gen";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { NativeSelect } from "@/components/ui/native-select";
import { useI18n } from "@/i18n/locale";

import { countText } from "./actions";
import type { ActionRunner } from "./useActionRunner";

/**
 * The list toolbar's action menu: pick an action, run it on the selected
 * rows. A native <select> keeps it keyboard-friendly and CSP-safe.
 */
export function ActionBar({
  model,
  actions,
  selected,
  limit,
  runner,
  onClear,
}: {
  model: ModelMeta;
  actions: ActionMeta[];
  selected: readonly string[];
  /** Most rows one action may run on (`max_action_keys`). */
  limit: number;
  runner: ActionRunner;
  onClear: () => void;
}) {
  const i18n = useI18n();
  const { t } = i18n;
  const id = useId();
  const [name, setName] = useState("");
  const action = actions.find((candidate) => candidate.name === name);
  const count = selected.length;

  return (
    <div
      role="toolbar"
      aria-label={t("common.actions")}
      className="flex flex-wrap items-end gap-3 rounded-md border border-border px-3 py-2"
    >
      <div className="flex flex-col gap-1">
        <Label htmlFor={id}>{t("actions.action")}</Label>
        <NativeSelect
          id={id}
          value={name}
          onChange={(event) => {
            setName(event.target.value);
          }}
        >
          <option value="">{t("actions.choose")}</option>
          {actions.map((candidate) => (
            <option key={candidate.name} value={candidate.name}>
              {candidate.label}
            </option>
          ))}
        </NativeSelect>
      </div>
      <Button
        variant={action?.destructive === true ? "destructive" : "default"}
        disabled={action === undefined || count === 0 || runner.running}
        onClick={() => {
          if (action !== undefined) runner.request(action, selected);
        }}
      >
        <Play aria-hidden className="size-4" />
        {runner.running ? t("common.running") : t("common.run")}
      </Button>
      <p role="status" className="text-sm text-muted-foreground">
        {count === 0
          ? t("actions.selectRows")
          : t("actions.selected", { records: countText(count, model, i18n) })}
        {count >= limit && t("actions.atMost", { count: limit })}
      </p>
      {count > 0 && (
        <Button variant="ghost" size="sm" onClick={onClear}>
          {t("actions.clear")}
        </Button>
      )}
    </div>
  );
}
