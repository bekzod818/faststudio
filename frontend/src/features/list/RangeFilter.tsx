import { X } from "lucide-react";
import { useId, useRef, useState, type FormEvent } from "react";

import type { FieldMeta } from "@/api/contract.gen";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { useI18n } from "@/i18n/locale";

import {
  boundToInput,
  boundsInOrder,
  inputToBound,
  type Bound,
  type Bounds,
  type RangeKind,
} from "./filters";

interface Problem {
  message: string;
  /** The inputs the message is about. */
  bounds: Bound[];
}

const INPUT_WIDTH: Record<RangeKind, string> = {
  date_range: "w-40",
  datetime_range: "w-52",
  number_range: "w-28",
};

/**
 * From/to inputs of a date, datetime or number range filter (ADR-0032). The
 * range is applied with the Apply button or Enter, never while typing, and
 * checked first: a value the column cannot take, or a "from" after "to",
 * is explained next to the fields instead of being sent.
 */
export function RangeFilter({
  kind,
  field,
  bounds,
  onApply,
}: {
  kind: RangeKind;
  field: FieldMeta;
  /** The applied bounds (wire values from the URL). */
  bounds: Bounds;
  onApply: (bounds: Bounds) => void;
}) {
  const { t } = useI18n();
  const id = useId();
  const errorId = `${id}-error`;
  const applied: Record<Bound, string> = {
    gte: boundToInput(kind, field, bounds.gte),
    lte: boundToInput(kind, field, bounds.lte),
  };
  const [draft, setDraft] = useState(applied);
  const [problem, setProblem] = useState<Problem | null>(null);
  // The URL owns the range: a change from outside (back button, "Clear
  // filters") replaces what is in the inputs.
  const [seen, setSeen] = useState(applied);
  if (seen.gte !== applied.gte || seen.lte !== applied.lte) {
    setSeen(applied);
    setDraft(applied);
    setProblem(null);
  }
  const inputs = useRef<Partial<Record<Bound, HTMLInputElement | null>>>({});
  const active = bounds.gte !== undefined || bounds.lte !== undefined;

  const submit = (event: FormEvent) => {
    event.preventDefault();
    const next: Bounds = {};
    for (const bound of ["gte", "lte"] as const) {
      const result = inputToBound(kind, field, bound, draft[bound]);
      if (!result.ok) {
        setProblem({ message: result.message, bounds: [bound] });
        inputs.current[bound]?.focus();
        return;
      }
      if (result.value !== null) next[bound] = result.value;
    }
    if (!boundsInOrder(kind, next)) {
      setProblem({ message: t("list.rangeOrder"), bounds: ["gte", "lte"] });
      inputs.current.gte?.focus();
      return;
    }
    setProblem(null);
    if (next.gte !== bounds.gte || next.lte !== bounds.lte) onApply(next);
  };

  const input = (bound: Bound) => {
    const inputId = `${id}-${bound}`;
    const invalid = problem?.bounds.includes(bound) ?? false;
    return (
      <div className="flex flex-col gap-1">
        <Label htmlFor={inputId} className="text-xs text-muted-foreground">
          {bound === "gte" ? t("list.from") : t("list.to")}
        </Label>
        <Input
          ref={(element) => {
            inputs.current[bound] = element;
          }}
          id={inputId}
          className={INPUT_WIDTH[kind]}
          {...(kind === "date_range"
            ? { type: "date" }
            : kind === "datetime_range"
              ? { type: "datetime-local" }
              : {
                  type: "text",
                  inputMode: field.type === "integer" ? "numeric" : "decimal",
                  autoComplete: "off",
                  spellCheck: false,
                })}
          value={draft[bound]}
          aria-invalid={invalid}
          aria-describedby={invalid ? errorId : undefined}
          onChange={(event) => {
            setDraft((current) => ({ ...current, [bound]: event.target.value }));
          }}
        />
      </div>
    );
  };

  return (
    <form noValidate onSubmit={submit} className="flex flex-col gap-1">
      <fieldset className="flex min-w-0 flex-wrap items-end gap-2">
        <legend className="mb-1 text-sm font-medium leading-none">{field.label}</legend>
        {input("gte")}
        {input("lte")}
        <Button
          type="submit"
          variant="outline"
          aria-label={t("list.applyFilter", { field: field.label })}
        >
          {t("list.apply")}
        </Button>
        {active && (
          <Button
            type="button"
            variant="ghost"
            size="icon"
            aria-label={t("form.clear", { field: field.label })}
            onClick={() => {
              onApply({});
              // The button goes away: keep the keyboard in this fieldset.
              inputs.current.gte?.focus();
            }}
          >
            <X aria-hidden className="size-4" />
          </Button>
        )}
        {problem !== null && (
          <p id={errorId} role="alert" className="basis-full text-sm text-destructive">
            {problem.message}
          </p>
        )}
      </fieldset>
    </form>
  );
}
