import {
  useCallback,
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { useController, useForm, type Control } from "react-hook-form";
import { NavigationType, useBlocker } from "react-router-dom";

import { ApiError } from "@/api/client";
import type { FieldMeta, JsonValue, ModelMeta, Row } from "@/api/contract.gen";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Label } from "@/components/ui/label";
import { translate, useI18n } from "@/i18n/locale";
import { toast } from "@/lib/toast";
import { setUnsavedChanges, skipsGuard } from "@/lib/unsaved";

import {
  buildBody,
  changedNames,
  initialValues,
  isEditable,
  type FormValues,
  type Mode,
} from "./codec";
import { FieldInput } from "./FieldInput";
import { widgetOf } from "@/features/fields/safe";

export interface RecordFormProps {
  model: ModelMeta;
  mode: Mode;
  /** The record being edited (edit mode). */
  row?: Row | undefined;
  /** Show every field read-only (editing disabled for this model). */
  readOnly?: boolean;
  submitLabel: string;
  onSubmit: (body: Record<string, JsonValue>) => Promise<Row>;
  onSaved: (row: Row) => void;
  /** Extra buttons next to submit (e.g. delete). */
  actions?: ReactNode;
  /**
   * Fixed values on create (a related panel's parent, ADR-0021): they start
   * the form, cannot be changed, and `labels` names relation values.
   */
  preset?: Preset | undefined;
}

export interface Preset {
  values: Record<string, JsonValue>;
  labels: Record<string, string>;
}

/**
 * Schema-driven create/edit form. Validates with the same rules as the
 * server (codec.ts), sends only changed fields on edit, shows server
 * validation errors next to their fields, and guards unsaved changes.
 */
export function RecordForm(props: RecordFormProps) {
  const { model, mode, row, readOnly = false } = props;
  const { t } = useI18n();
  const fields =
    mode === "create" ? model.fields.filter((field) => isEditable(field, "create")) : model.fields;
  // Many-to-many fields this record has more links in than the form can show.
  const truncated = new Set(row?.truncated ?? []);
  const preset = mode === "create" ? props.preset : undefined;
  const form = useForm<FormValues>({
    defaultValues: initialValues(fields, row?.data ?? presetData(fields, preset)),
  });
  const [formError, setFormError] = useState<string | null>(null);
  // File fields with an upload running: the form is not saved meanwhile.
  const [uploading, setUploading] = useState<ReadonlySet<string>>(new Set());
  const busy = useCallback((name: string, running: boolean) => {
    setUploading((current) => {
      if (current.has(name) === running) return current;
      const next = new Set(current);
      if (running) next.add(name);
      else next.delete(name);
      return next;
    });
  }, []);
  const alertRef = useRef<HTMLParagraphElement>(null);
  const { isDirty, isSubmitting } = form.formState;

  // Read at navigation time; cleared right before a successful save navigates.
  const guard = useRef(false);
  // A running upload counts as an unsaved change: leaving would cancel it.
  const unsaved = (isDirty || uploading.size > 0) && !readOnly;
  useLayoutEffect(() => {
    guard.current = unsaved;
  }, [unsaved]);
  // The skip flag lives in location state, which history keeps: honour it
  // only for the navigation that set it, never for back/forward ("POP").
  const blocker = useBlocker(
    ({ nextLocation, historyAction }) =>
      guard.current && !(historyAction !== NavigationType.Pop && skipsGuard(nextLocation.state)),
  );
  const formId = useId();
  useEffect(() => {
    setUnsavedChanges(formId, unsaved);
    return () => {
      setUnsavedChanges(formId, false);
    };
  }, [formId, unsaved]);
  useEffect(() => {
    if (!unsaved) return;
    const warn = (event: BeforeUnloadEvent) => {
      event.preventDefault();
    };
    window.addEventListener("beforeunload", warn);
    return () => {
      window.removeEventListener("beforeunload", warn);
    };
  }, [unsaved]);

  const save = async (values: FormValues) => {
    setFormError(null);
    // Compared with the starting values rather than taken from RHF's
    // dirtyFields, whose shape for list values is per item.
    const start = form.formState.defaultValues as FormValues | undefined;
    const changed = mode === "edit" ? changedNames(values, start ?? {}) : undefined;
    // Save stays enabled so everyone can find it (#158); with nothing to
    // send it says so (a polite status) and makes no request.
    if (changed?.size === 0) {
      toast.info(t("form.noChanges"));
      return;
    }
    const { body, errors } = buildBody(fields, values, mode, changed, truncated);
    const invalid = Object.entries(errors);
    if (invalid.length > 0) {
      for (const [name, message] of invalid) form.setError(name, { type: "client", message });
      setFormError(t("form.fixFields"));
      form.setFocus(invalid[0]?.[0] ?? "");
      return;
    }
    try {
      const saved = await props.onSubmit(body);
      guard.current = false;
      setUnsavedChanges(formId, false);
      form.reset(initialValues(fields, saved.data));
      props.onSaved(saved);
    } catch (error) {
      const placed: string[] = [];
      setFormError(
        applyServerError(error, fields, (name, fieldError) => {
          placed.push(name);
          form.setError(name, fieldError);
        }),
      );
      // Keyboard and screen-reader users land on the problem, as with client errors.
      const first = fields.find((field) => placed.includes(field.name));
      if (first !== undefined) form.setFocus(first.name);
      else requestAnimationFrame(() => alertRef.current?.focus());
    }
  };

  return (
    <form
      noValidate
      onSubmit={(event) => void form.handleSubmit(save)(event)}
      className="flex max-w-2xl flex-col gap-5"
    >
      {formError !== null && (
        <p
          ref={alertRef}
          tabIndex={-1}
          role="alert"
          className="rounded-md border border-destructive px-3 py-2 text-sm text-destructive"
        >
          {formError}
        </p>
      )}
      {fields.map((field) => (
        <FieldRow
          key={field.name}
          field={field}
          control={form.control}
          identity={model.identity}
          mode={mode}
          disabled={readOnly || !isEditable(field, mode, truncated) || isPreset(preset, field.name)}
          truncated={truncated.has(field.name)}
          relationLabel={row?.labels[field.name] ?? preset?.labels[field.name]}
          manyLabels={row?.many_labels[field.name]}
          pk={row?.pk}
          onBusy={busy}
          onEdit={() => {
            form.clearErrors(field.name);
            if (formError !== null) setFormError(null);
          }}
        />
      ))}
      {(!readOnly || props.actions !== undefined) && (
        <div className="flex flex-wrap items-center gap-2 border-t border-border pt-4">
          {!readOnly && (
            <Button type="submit" disabled={isSubmitting || uploading.size > 0}>
              {isSubmitting
                ? t("common.saving")
                : uploading.size > 0
                  ? t("form.uploading")
                  : props.submitLabel}
            </Button>
          )}
          {props.actions}
        </div>
      )}
      <ConfirmDialog
        open={blocker.state === "blocked"}
        title={t("form.leave")}
        description={t("form.leaveText")}
        confirmLabel={t("common.discardChanges")}
        cancelLabel={t("common.stay")}
        destructive
        onConfirm={() => {
          blocker.proceed?.();
        }}
        onCancel={() => {
          blocker.reset?.();
        }}
      />
    </form>
  );
}

/** Create defaults with the preset values in place; undefined without a preset. */
function presetData(
  fields: FieldMeta[],
  preset: Preset | undefined,
): Record<string, unknown> | undefined {
  if (preset === undefined) return undefined;
  return Object.fromEntries(
    fields.map((field) => [
      field.name,
      isPreset(preset, field.name) ? preset.values[field.name] : field.default,
    ]),
  );
}

function isPreset(preset: Preset | undefined, name: string): boolean {
  return preset !== undefined && Object.hasOwn(preset.values, name);
}

/** Maps a failed save to field errors; returns the form-level message. */
function applyServerError(
  error: unknown,
  fields: FieldMeta[],
  setError: (name: string, error: { type: string; message: string }) => void,
): string {
  const { t } = translate();
  if (!(error instanceof ApiError)) return t("form.saveFailed");
  if (error.code === "validation_error" && error.details !== null) {
    const names = new Set(fields.map((field) => field.name));
    const unplaced: string[] = [];
    for (const issue of error.details) {
      const name = issue.loc[0];
      if (typeof name === "string" && names.has(name)) {
        setError(name, { type: "server", message: issue.msg });
      } else {
        unplaced.push(issue.msg);
      }
    }
    return unplaced.length > 0
      ? t("form.fixFieldsMore", { details: unplaced.join(" ") })
      : t("form.fixFields");
  }
  return error.message;
}

function FieldRow({
  field,
  control,
  identity,
  mode,
  disabled,
  truncated,
  relationLabel,
  manyLabels,
  pk,
  onBusy,
  onEdit,
}: {
  field: FieldMeta;
  control: Control<FormValues>;
  identity: string;
  mode: Mode;
  disabled: boolean;
  /** A many-to-many field with more links than `max_items` on this record. */
  truncated: boolean;
  relationLabel: string | undefined;
  manyLabels: Partial<Record<string, string>> | undefined;
  pk: string | undefined;
  onBusy: (name: string, running: boolean) => void;
  onEdit: () => void;
}) {
  const name = field.name;
  const { t, locale } = useI18n();
  const reportBusy = useCallback(
    (running: boolean) => {
      onBusy(name, running);
    },
    [name, onBusy],
  );
  const { field: input, fieldState } = useController({ name: field.name, control });
  const id = `field-${field.name}`;
  const helpId = field.help_text !== null ? `${id}-help` : undefined;
  const truncatedId = truncated ? `${id}-truncated` : undefined;
  const errorId = fieldState.error !== undefined ? `${id}-error` : undefined;
  const describedBy = [helpId, truncatedId, errorId].filter(Boolean).join(" ") || undefined;
  // A checkbox sits beside its label; a radio group (widget) stays below it.
  const inline = field.type === "boolean" && !field.nullable && widgetOf(field) !== "radio";

  return (
    <div
      className={inline ? "flex flex-wrap items-center gap-x-3 gap-y-1" : "flex flex-col gap-1.5"}
    >
      {/* The id names radio groups (aria-labelledby): a <label> cannot label a group. */}
      <Label id={`${id}-label`} htmlFor={id} className={inline ? "order-2" : undefined}>
        {field.label}
        {field.required && !disabled && (
          <span aria-hidden className="ml-0.5 text-destructive">
            *
          </span>
        )}
      </Label>
      <div className={inline ? "order-1" : undefined}>
        <FieldInput
          id={id}
          field={field}
          identity={identity}
          value={input.value}
          relationLabel={relationLabel}
          manyLabels={manyLabels}
          disabled={disabled}
          allowEmpty={field.nullable || (mode === "create" && !field.required)}
          invalid={fieldState.error !== undefined}
          describedBy={describedBy}
          onChange={(value) => {
            input.onChange(value);
            onEdit();
          }}
          onBlur={input.onBlur}
          inputRef={input.ref}
          pk={pk}
          onBusy={reportBusy}
        />
      </div>
      {field.help_text !== null && (
        <p id={helpId} className="order-3 w-full text-xs text-muted-foreground">
          {field.help_text}
        </p>
      )}
      {truncated && (
        <p id={truncatedId} className="order-3 w-full text-xs text-muted-foreground">
          {t("form.manyCapped", {
            max: field.max_items ?? 0,
            field: field.label.toLocaleLowerCase(locale),
          })}
        </p>
      )}
      {fieldState.error !== undefined && (
        <p id={errorId} className="order-4 w-full text-sm text-destructive">
          {fieldState.error.message}
        </p>
      )}
    </div>
  );
}
