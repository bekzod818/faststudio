import { forwardRef } from "react";

import type { FieldMeta } from "@/api/contract.gen";
import { Input } from "@/components/ui/input";
import { NativeSelect } from "@/components/ui/native-select";
import { Textarea } from "@/components/ui/textarea";
import { useI18n } from "@/i18n/locale";
import type { Translator } from "@/i18n/translate";
import { cn } from "@/lib/utils";
import { safeColor, safeHttpUrl, safeMailto, widgetOf } from "@/features/fields/safe";

import type { FileValue, FormValue } from "./codec";
import { FileField } from "./FileField";
import { ManyPicker } from "./ManyPicker";
import { RelationPicker } from "./RelationPicker";

export interface FieldInputProps {
  id: string;
  field: FieldMeta;
  /** The model the form belongs to (relation choices are served per field). */
  identity: string;
  value: FormValue;
  /** Display label of the current foreign-key value, from `Row.labels`. */
  relationLabel: string | undefined;
  /** Labels of the current many-to-many keys, from `Row.many_labels`. */
  manyLabels: Partial<Record<string, string>> | undefined;
  disabled: boolean;
  /** Whether "no value" is a valid choice (nullable, or optional on create). */
  allowEmpty: boolean;
  invalid: boolean;
  describedBy: string | undefined;
  onChange: (value: FormValue) => void;
  onBlur: () => void;
  /** Lets the form move focus to the first invalid field. */
  inputRef: (element: HTMLElement | null) => void;
  /** The record's key (edit): file fields link the stored file. */
  pk?: string | undefined;
  /** File fields: an upload is running. */
  onBusy?: ((busy: boolean) => void) | undefined;
}

const NO_FILE: FileValue = { name: null, token: null };

/** The input widget for one field, chosen by its type (docs/api-contract.md). */
export function FieldInput(props: FieldInputProps) {
  const { id, field, value, disabled, invalid, describedBy, onChange, onBlur } = props;
  const { t } = useI18n();
  const common = {
    ref: props.inputRef,
    id,
    disabled,
    onBlur,
    "aria-invalid": invalid,
    "aria-describedby": describedBy,
    // Meaningless for a checkbox (unchecked is a valid answer).
    "aria-required": field.type === "boolean" && !field.nullable ? undefined : field.required,
  };
  const text = typeof value === "string" ? value : "";
  const widget = widgetOf(field);
  const widgetInput = widget === null ? null : renderWidget(props, widget, common, text, t);
  if (widgetInput !== null) return widgetInput;

  switch (field.type) {
    case "boolean":
      if (typeof value === "boolean") {
        return (
          <input
            {...common}
            type="checkbox"
            className="size-4 accent-primary"
            checked={value}
            onChange={(event) => {
              onChange(event.target.checked);
            }}
          />
        );
      }
      return (
        <NativeSelect
          {...common}
          value={text}
          onChange={(event) => {
            onChange(event.target.value);
          }}
        >
          <option value="">—</option>
          <option value="true">{t("common.yes")}</option>
          <option value="false">{t("common.no")}</option>
        </NativeSelect>
      );
    case "enum":
      return (
        <NativeSelect
          {...common}
          value={text}
          onChange={(event) => {
            onChange(event.target.value);
          }}
        >
          {(props.allowEmpty || text === "") && <option value="">—</option>}
          {(field.choices ?? []).map((choice) => (
            <option key={choice.value} value={choice.value}>
              {choice.label}
            </option>
          ))}
        </NativeSelect>
      );
    case "text":
    case "json":
      return (
        <Textarea
          {...common}
          rows={field.type === "json" ? 6 : 4}
          spellCheck={field.type === "text"}
          className={cn(field.type === "json" && "font-mono text-xs")}
          value={text}
          onChange={(event) => {
            onChange(event.target.value);
          }}
        />
      );
    case "foreign_key":
      if (field.relation?.target_identity != null) {
        return (
          <RelationPicker
            id={id}
            label={field.label}
            identity={props.identity}
            field={field.name}
            value={text}
            initialLabel={props.relationLabel}
            nullable={props.allowEmpty}
            disabled={disabled}
            invalid={invalid}
            describedBy={describedBy}
            inputRef={props.inputRef}
            onChange={onChange}
          />
        );
      }
      return (
        <PlainInput
          {...common}
          value={text}
          onChange={onChange}
          inputMode={field.relation?.value_type === "integer" ? "numeric" : undefined}
        />
      );
    case "integer":
      return <PlainInput {...common} value={text} onChange={onChange} inputMode="numeric" />;
    case "float":
    case "decimal":
      return <PlainInput {...common} value={text} onChange={onChange} inputMode="decimal" />;
    case "date":
      return <PlainInput {...common} value={text} onChange={onChange} type="date" />;
    case "time":
      return <PlainInput {...common} value={text} onChange={onChange} type="time" step={1} />;
    case "datetime":
      return (
        <PlainInput {...common} value={text} onChange={onChange} type="datetime-local" step={1} />
      );
    case "uuid":
      return (
        <PlainInput
          {...common}
          value={text}
          onChange={onChange}
          className="font-mono"
          spellCheck={false}
        />
      );
    case "many_to_many":
      return (
        <ManyPicker
          id={id}
          label={field.label}
          identity={props.identity}
          field={field.name}
          value={Array.isArray(value) ? value : []}
          initialLabels={props.manyLabels}
          maxItems={field.max_items}
          // Without a registered target there are no options to choose from.
          disabled={disabled || field.relation?.target_identity == null}
          invalid={invalid}
          describedBy={describedBy}
          inputRef={props.inputRef}
          onChange={onChange}
          onBlur={onBlur}
        />
      );
    case "file":
    case "image":
      return (
        <FileField
          id={id}
          field={field}
          identity={props.identity}
          pk={props.pk}
          value={typeof value === "object" && !Array.isArray(value) ? value : NO_FILE}
          disabled={disabled}
          allowEmpty={props.allowEmpty}
          invalid={invalid}
          describedBy={describedBy}
          onChange={onChange}
          onBusy={props.onBusy}
          inputRef={props.inputRef}
        />
      );
    case "unsupported":
      return <PlainInput {...common} value={text} onChange={onChange} readOnly />;
    default:
      return <PlainInput {...common} value={text} onChange={onChange} />;
  }
}

type Common = {
  ref: (element: HTMLElement | null) => void;
  id: string;
  disabled: boolean;
  onBlur: () => void;
  "aria-invalid": boolean;
  "aria-describedby": string | undefined;
  "aria-required": boolean | undefined;
};

/** The input for a `ModelAdmin.widgets` choice, or null to use the type's default. */
function renderWidget(
  props: FieldInputProps,
  widget: string,
  common: Common,
  text: string,
  t: Translator["t"],
): React.ReactElement | null {
  const { field, onChange } = props;
  const stringType = field.type === "string";
  if (stringType && widget === "textarea") {
    return (
      <Textarea
        {...common}
        rows={4}
        value={text}
        onChange={(event) => {
          onChange(event.target.value);
        }}
      />
    );
  }
  if (stringType && (widget === "email" || widget === "url" || widget === "tel")) {
    const href =
      widget === "url" ? safeHttpUrl(text) : widget === "email" ? safeMailto(text) : null;
    return (
      <div className="flex flex-col gap-1">
        <PlainInput
          {...common}
          value={text}
          onChange={onChange}
          type={widget}
          spellCheck={false}
          autoComplete="off"
        />
        {href !== null && (
          <a
            href={href}
            // A new tab: following the link never leaves a form with unsaved edits.
            target="_blank"
            rel="noopener noreferrer"
            className="self-start text-xs text-primary underline-offset-4 hover:underline"
          >
            {widget === "url" ? t("form.openLink") : t("form.writeEmail")}
          </a>
        )}
      </div>
    );
  }
  if (stringType && widget === "color") {
    const color = safeColor(text);
    return (
      <div className="flex items-center gap-2">
        <input
          type="color"
          aria-label={t("form.colour", { field: field.label })}
          className="h-9 w-12 rounded-md border border-border bg-background"
          disabled={common.disabled}
          value={color ?? "#000000"}
          onChange={(event) => {
            onChange(event.target.value);
          }}
        />
        <PlainInput {...common} value={text} onChange={onChange} className="font-mono" />
      </div>
    );
  }
  if (widget === "radio" && (field.type === "enum" || field.type === "boolean")) {
    const options =
      field.type === "boolean"
        ? [
            { value: "true", label: t("common.yes") },
            { value: "false", label: t("common.no") },
          ]
        : (field.choices ?? []);
    const current = typeof props.value === "boolean" ? String(props.value) : text;
    return (
      <div
        role="radiogroup"
        id={common.id}
        aria-labelledby={`${common.id}-label`}
        aria-describedby={common["aria-describedby"]}
        aria-invalid={common["aria-invalid"]}
        aria-required={common["aria-required"]}
        className="flex flex-wrap gap-4"
      >
        {props.allowEmpty && (
          <RadioOption
            name={common.id}
            value=""
            label="—"
            ariaLabel={t("common.noValue")}
            checked={current === ""}
            disabled={common.disabled}
            onChange={() => {
              onChange("");
            }}
          />
        )}
        {options.map((option, index) => (
          <RadioOption
            key={option.value}
            name={common.id}
            value={option.value}
            label={option.label}
            checked={current === option.value}
            disabled={common.disabled}
            attach={index === 0 ? common.ref : undefined}
            onChange={() => {
              // A non-nullable boolean is a checkbox value (true/false), not text.
              onChange(typeof props.value === "boolean" ? option.value === "true" : option.value);
            }}
          />
        ))}
      </div>
    );
  }
  if (widget === "code" && (field.type === "text" || field.type === "json")) {
    return (
      <Textarea
        {...common}
        rows={8}
        spellCheck={false}
        className="font-mono text-xs"
        value={text}
        onChange={(event) => {
          onChange(event.target.value);
        }}
      />
    );
  }
  return null; // a widget that does not fit the type: the default input
}

function RadioOption({
  name,
  value,
  label,
  checked,
  disabled,
  attach,
  ariaLabel,
  onChange,
}: {
  name: string;
  value: string;
  label: string;
  checked: boolean;
  disabled: boolean;
  /** Lets the form focus the group (first option). */
  attach?: ((element: HTMLElement | null) => void) | undefined;
  ariaLabel?: string;
  onChange: () => void;
}) {
  return (
    <label className="inline-flex items-center gap-2 text-sm">
      <input
        ref={attach}
        type="radio"
        aria-label={ariaLabel}
        name={name}
        value={value}
        checked={checked}
        disabled={disabled}
        className="size-4 accent-primary"
        onChange={onChange}
      />
      {label}
    </label>
  );
}

type PlainInputProps = Omit<React.ComponentProps<typeof Input>, "onChange" | "value"> & {
  value: string;
  onChange: (value: string) => void;
};

const PlainInput = forwardRef<HTMLInputElement, PlainInputProps>(function PlainInput(
  { onChange, ...props },
  ref,
) {
  return (
    <Input
      {...props}
      ref={ref}
      onChange={(event) => {
        onChange(event.target.value);
      }}
    />
  );
});
