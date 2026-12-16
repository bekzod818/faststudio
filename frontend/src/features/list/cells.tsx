import { Check, X } from "lucide-react";

import type { FieldMeta, Row } from "@/api/contract.gen";
import { Badge } from "@/components/ui/badge";
import { parseWireDateTime } from "@/lib/datetime";
import { safeColor, safeHttpUrl, safeMailto, widgetOf } from "@/features/fields/safe";
import { fileUrl } from "@/features/form/files";
import { useI18n } from "@/i18n/locale";
import type { Locale } from "@/i18n/types";
import { useConfig } from "@/lib/config-context";

const JSON_PREVIEW = 80;
const dateTimeFormats = new Map<Locale, Intl.DateTimeFormat>();

/** One formatter per locale: building one per cell is slow in long lists. */
function dateTimeFormat(locale: Locale): Intl.DateTimeFormat {
  let format = dateTimeFormats.get(locale);
  if (format === undefined) {
    format = new Intl.DateTimeFormat(locale, { dateStyle: "medium", timeStyle: "short" });
    dateTimeFormats.set(locale, format);
  }
  return format;
}

function Empty() {
  const { t } = useI18n();
  return (
    <>
      <span aria-hidden className="text-muted-foreground">
        —
      </span>
      <span className="sr-only">{t("common.empty")}</span>
    </>
  );
}

function asText(value: unknown): string {
  if (typeof value === "string") return value;
  if (typeof value === "number" || typeof value === "boolean") return String(value);
  return JSON.stringify(value);
}

/** The name of a file field's value, `{"name": ...}` (ADR-0023). */
function fileName(value: unknown): string {
  if (typeof value === "object" && value !== null && !Array.isArray(value)) {
    const name: unknown = (value as Record<string, unknown>).name;
    if (typeof name === "string") return name;
  }
  return asText(value);
}

function DateTimeValue({ value, aware }: { value: string; aware: boolean }) {
  // Offset-less values of timezone-aware columns are UTC (e.g. from SQLite),
  // as in the form; naive columns show their stored wall-clock time.
  const { locale } = useI18n();
  const parsed = parseWireDateTime(value, aware);
  if (Number.isNaN(parsed.getTime())) return <>{value}</>;
  return (
    <time dateTime={value} title={value}>
      {dateTimeFormat(locale).format(parsed)}
    </time>
  );
}

/**
 * A string value shown with its widget: a link only for a safe http(s) URL or
 * a strict e-mail address, a swatch only for a `#rrggbb` colour (ADR-0019 B3).
 * Anything else is plain text.
 */
export function WidgetText({ widget, text }: { widget: string | null; text: string }) {
  if (widget === "url") {
    const href = safeHttpUrl(text);
    if (href !== null) {
      return (
        <a
          href={href}
          rel="noopener noreferrer"
          className="block max-w-xs truncate text-primary underline-offset-4 hover:underline"
          title={href}
        >
          {text}
        </a>
      );
    }
  }
  if (widget === "email") {
    const href = safeMailto(text);
    if (href !== null) {
      return (
        <a
          href={href}
          rel="noopener noreferrer"
          className="text-primary underline-offset-4 hover:underline"
        >
          {text}
        </a>
      );
    }
  }
  if (widget === "color") {
    const color = safeColor(text);
    if (color !== null) {
      return (
        <span className="inline-flex items-center gap-2">
          {/* Set through the CSSOM (React's style prop), which the CSP allows. */}
          <span
            aria-hidden
            data-testid="color-swatch"
            className="inline-block size-4 rounded-sm border border-border"
            style={{ backgroundColor: color }}
          />
          <span className="font-mono text-xs">{text}</span>
        </span>
      );
    }
  }
  return (
    <span className="block max-w-xs truncate" title={text}>
      {text}
    </span>
  );
}

/** A stored file's name, linking its download. */
function FileLink({
  identity,
  field,
  row,
  name,
}: {
  identity: string;
  field: FieldMeta;
  row: Row;
  name: string;
}) {
  const { apiUrl } = useConfig();
  const { t } = useI18n();
  return (
    <a
      href={fileUrl(apiUrl, identity, row.pk, field.name)}
      download
      title={t("common.download", { name })}
      className="block max-w-xs truncate text-primary underline-offset-4 hover:underline"
    >
      {name}
    </a>
  );
}

/**
 * One table cell, rendered by field type. Values are always text, never HTML.
 * With `identity`, file fields link their download (leave it out inside
 * another link).
 */
export function CellValue({
  field,
  row,
  identity,
}: {
  field: FieldMeta;
  row: Row;
  identity?: string | undefined;
}) {
  const { t } = useI18n();
  const value = row.data[field.name];
  if (value === null || value === undefined) return <Empty />;
  const widget = widgetOf(field);
  if (widget !== null && field.type === "string") {
    return <WidgetText widget={widget} text={asText(value)} />;
  }

  switch (field.type) {
    case "boolean":
      return value === true ? (
        <>
          <Check aria-hidden className="size-4 text-foreground" />
          <span className="sr-only">{t("common.yes")}</span>
        </>
      ) : (
        <>
          <X aria-hidden className="size-4 text-muted-foreground" />
          <span className="sr-only">{t("common.no")}</span>
        </>
      );
    case "enum": {
      const text = asText(value);
      const label = field.choices?.find((choice) => choice.value === text)?.label ?? text;
      return <Badge>{label}</Badge>;
    }
    case "foreign_key":
      // Own keys only: a field named "constructor" must not read Object.prototype.
      return (
        <>
          {Object.hasOwn(row.labels, field.name)
            ? (row.labels[field.name] ?? asText(value))
            : asText(value)}
        </>
      );
    case "datetime":
      return typeof value === "string" ? (
        <DateTimeValue value={value} aware={field.timezone === true} />
      ) : (
        <>{asText(value)}</>
      );
    case "json": {
      const text = asText(value);
      return (
        <code className="font-mono text-xs" title={text}>
          {text.length > JSON_PREVIEW ? `${text.slice(0, JSON_PREVIEW)}…` : text}
        </code>
      );
    }
    case "uuid":
      return <span className="font-mono text-xs">{asText(value)}</span>;
    case "file":
    case "image": {
      // `{"name": ...}` (ADR-0023): the name only; the key never reaches the client.
      const name = fileName(value);
      if (identity !== undefined) {
        return <FileLink identity={identity} field={field} row={row} name={name} />;
      }
      return (
        <span className="block max-w-xs truncate" title={name}>
          {name}
        </span>
      );
    }
    case "text":
    case "string":
    case "unsupported": {
      const text = asText(value);
      return (
        <span className="block max-w-xs truncate" title={text}>
          {text}
        </span>
      );
    }
    default:
      return <>{asText(value)}</>;
  }
}
