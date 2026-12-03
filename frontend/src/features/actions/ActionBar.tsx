import { Play } from "lucide-react";
import { useId, useState } from "react";

import type { ActionMeta, ModelMeta } from "@/api/contract.gen";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { NativeSelect } from "@/components/ui/native-select";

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
  const id = useId();
  const [name, setName] = useState("");
  const action = actions.find((candidate) => candidate.name === name);
  const count = selected.length;

  return (
    <div
      role="toolbar"
      aria-label="Actions"
      className="flex flex-wrap items-end gap-3 rounded-md border border-border px-3 py-2"
    >
      <div className="flex flex-col gap-1">
        <Label htmlFor={id}>Action</Label>
        <NativeSelect
          id={id}
          value={name}
          onChange={(event) => {
            setName(event.target.value);
          }}
        >
          <option value="">Choose an action…</option>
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
        {runner.running ? "Running…" : "Run"}
      </Button>
      <p role="status" className="text-sm text-muted-foreground">
        {count === 0 ? "Select rows to run an action." : `${countText(count, model)} selected`}
        {count >= limit && ` (at most ${String(limit)} at once)`}
      </p>
      {count > 0 && (
        <Button variant="ghost" size="sm" onClick={onClear}>
          Clear selection
        </Button>
      )}
    </div>
  );
}
