import { useState, type ReactNode } from "react";

import { ApiError } from "@/api/client";
import type { ActionMeta, ActionResponse, ModelMeta } from "@/api/contract.gen";
import { useRunAction } from "@/api/hooks";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { toast } from "@/lib/toast";

import { countText, needsConfirmation } from "./actions";

type Keys = [string, ...string[]];

interface Pending {
  action: ActionMeta;
  pks: Keys;
  warning: string | null;
}

export interface ActionRunner {
  /**
   * Run `action` on `pks`, asking first when the action wants a confirmation
   * or when `warning` (e.g. "unsaved changes will be lost") is given.
   */
  request: (action: ActionMeta, pks: readonly string[], warning?: string | null) => void;
  /** The confirmation dialog; render it once. */
  dialog: ReactNode;
  running: boolean;
}

function failureText(error: unknown): string {
  // `action_refused` carries the action's own message, already plain text.
  return error instanceof ApiError ? error.message : "The action failed. Try again.";
}

/**
 * Confirmation, request and result toast of a model's actions (ADR-0015).
 * Messages are rendered as text only, never as HTML or Markdown.
 */
export function useActionRunner(
  model: ModelMeta,
  onDone?: (action: ActionMeta, result: ActionResponse) => void,
): ActionRunner {
  const run = useRunAction(model.identity);
  const [pending, setPending] = useState<Pending | null>(null);

  const execute = (action: ActionMeta, pks: Keys) => {
    run.mutate(
      { name: action.name, pks },
      {
        onSuccess: (result) => {
          setPending(null);
          toast.success(result.message ?? `${action.label}: ${countText(result.count, model)}.`);
          onDone?.(action, result);
        },
        onError: (error) => {
          setPending(null);
          toast.error(failureText(error));
        },
      },
    );
  };

  const request: ActionRunner["request"] = (action, pks, warning = null) => {
    const [first, ...rest] = pks;
    if (first === undefined || run.isPending) return;
    const keys: Keys = [first, ...rest];
    if (needsConfirmation(action) || warning !== null) {
      setPending({ action, pks: keys, warning });
    } else {
      execute(action, keys);
    }
  };

  const dialog = (
    <ConfirmDialog
      open={pending !== null}
      title={pending === null ? "" : `${pending.action.label}?`}
      description={
        pending === null ? null : (
          <>
            <p>
              {pending.action.confirm ??
                `Run “${pending.action.label}” on ${countText(pending.pks.length, model)}?`}
            </p>
            {pending.warning !== null && <p className="mt-2">{pending.warning}</p>}
          </>
        )
      }
      confirmLabel={run.isPending ? "Running…" : (pending?.action.label ?? "Run")}
      destructive={pending?.action.destructive ?? false}
      busy={run.isPending}
      onConfirm={() => {
        if (pending !== null) execute(pending.action, pending.pks);
      }}
      onCancel={() => {
        setPending(null);
      }}
    />
  );

  return { request, dialog, running: run.isPending };
}
