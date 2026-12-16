import { useRef, useState, type ReactNode } from "react";

import { ApiError } from "@/api/client";
import type { ActionMeta, ActionResponse, ModelMeta } from "@/api/contract.gen";
import { useRunAction } from "@/api/hooks";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { translate, useI18n } from "@/i18n/locale";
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
  return error instanceof ApiError ? error.message : translate().t("actions.failed");
}

/**
 * Confirmation, request and result toast of a model's actions (ADR-0015).
 * Messages are rendered as text only, never as HTML or Markdown.
 */
export function useActionRunner(
  model: ModelMeta,
  onDone?: (action: ActionMeta, result: ActionResponse) => void,
): ActionRunner {
  const i18n = useI18n();
  const { t } = i18n;
  // Toasts are hook-level: they still show when the page was left meanwhile.
  const run = useRunAction<{ name: string; pks: Keys; action: ActionMeta }>(model.identity, {
    onSuccess: (result, { action }) => {
      toast.success(
        result.message ??
          translate().t("actions.done", {
            action: action.label,
            records: countText(result.count, model),
          }),
      );
    },
    onError: (error) => {
      toast.error(failureText(error));
    },
  });
  const [pending, setPending] = useState<Pending | null>(null);
  // Set at once (isPending arrives with a later render): no double submit.
  const inFlight = useRef(false);

  const execute = (action: ActionMeta, pks: Keys) => {
    if (inFlight.current) return;
    inFlight.current = true;
    run.mutate(
      { name: action.name, pks, action },
      {
        onSuccess: (result) => {
          onDone?.(action, result);
        },
        onSettled: () => {
          inFlight.current = false;
          setPending(null);
        },
      },
    );
  };

  const request: ActionRunner["request"] = (action, pks, warning = null) => {
    const [first, ...rest] = pks;
    if (first === undefined || inFlight.current) return;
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
      title={pending === null ? "" : t("actions.title", { action: pending.action.label })}
      description={
        pending === null ? null : (
          <>
            <p>
              {pending.action.confirm ??
                t("actions.confirm", {
                  action: pending.action.label,
                  records: countText(pending.pks.length, model, i18n),
                })}
            </p>
            {pending.warning !== null && <p className="mt-2">{pending.warning}</p>}
          </>
        )
      }
      confirmLabel={
        run.isPending ? t("common.running") : (pending?.action.label ?? t("common.run"))
      }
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
