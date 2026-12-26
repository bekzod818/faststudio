import { useEffect, useId, useRef, type ReactNode } from "react";

import { Button } from "@/components/ui/button";
import { useI18n } from "@/i18n/locale";

/** The fields a person can type in or choose from; hidden and disabled ones are skipped. */
const FIELDS = [
  "input:not([type=hidden]):not([disabled])",
  "select:not([disabled])",
  "textarea:not([disabled])",
].join(",");

/**
 * The first field in `dialog` that can be used: not in a disabled fieldset
 * either. (Fields in such a fieldset's first <legend> stay enabled in the
 * browser but are skipped here too; no dialog puts fields there.)
 */
function firstField(dialog: HTMLDialogElement): HTMLElement | undefined {
  return [...dialog.querySelectorAll<HTMLElement>(FIELDS)].find(
    (field) => field.closest("fieldset[disabled]") === null,
  );
}

/**
 * A modal confirmation built on the native <dialog> element: focus trapping,
 * Escape and the top layer come from the browser. Unlike portal/scroll-lock
 * dialog libraries it injects no <style> elements, so it works under the
 * admin's strict CSP.
 */
export function ConfirmDialog({
  open,
  title,
  description,
  confirmLabel,
  cancelLabel,
  destructive = false,
  busy = false,
  onConfirm,
  onCancel,
}: {
  open: boolean;
  title: string;
  description: ReactNode;
  confirmLabel: string;
  cancelLabel?: string;
  destructive?: boolean;
  busy?: boolean;
  onConfirm: () => void;
  onCancel: () => void;
}) {
  const { t } = useI18n();
  const ref = useRef<HTMLDialogElement>(null);
  const cancelRef = useRef<HTMLButtonElement>(null);
  const titleId = useId();
  const descriptionId = useId();

  useEffect(() => {
    const dialog = ref.current;
    if (dialog === null) return;
    if (open && !dialog.open) {
      dialog.showModal();
      // A dialog that holds a form starts on its first field (#161); a
      // confirmation starts on the safe choice.
      const field = firstField(dialog);
      field?.focus();
      // No field, or it would not take focus: the safe choice.
      if (field === undefined || document.activeElement !== field) cancelRef.current?.focus();
    }
    if (!open && dialog.open) dialog.close();
  }, [open]);

  return (
    <dialog
      ref={ref}
      aria-labelledby={titleId}
      aria-describedby={descriptionId}
      // Escape closes natively: report it as a cancel.
      onCancel={(event) => {
        event.preventDefault();
        if (!busy) onCancel();
      }}
      // The browser may close the dialog anyway (e.g. a repeated Escape):
      // keep the parent's state in sync, or reopen while an action runs.
      onClose={() => {
        if (!open) return;
        if (busy) ref.current?.showModal();
        else onCancel();
      }}
      // m-auto restores the browser's centering (the CSS reset zeroes margins).
      className="m-auto w-full max-w-md rounded-lg border border-border bg-card p-6 text-card-foreground shadow-xl backdrop:bg-black/50"
    >
      <h2 id={titleId} className="text-lg font-semibold">
        {title}
      </h2>
      <div id={descriptionId} className="mt-2 text-sm text-muted-foreground">
        {description}
      </div>
      <div className="mt-6 flex justify-end gap-2">
        <Button ref={cancelRef} variant="outline" onClick={onCancel} disabled={busy}>
          {cancelLabel ?? t("common.cancel")}
        </Button>
        <Button
          variant={destructive ? "destructive" : "default"}
          onClick={onConfirm}
          disabled={busy}
        >
          {confirmLabel}
        </Button>
      </div>
    </dialog>
  );
}
