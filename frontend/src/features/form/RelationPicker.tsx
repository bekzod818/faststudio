import { X } from "lucide-react";
import { useCallback, useEffect, useId, useRef, useState, type KeyboardEvent } from "react";

import type { ChoiceMeta } from "@/api/contract.gen";
import { useChoices } from "@/api/hooks";
import { Input } from "@/components/ui/input";
import { useI18n } from "@/i18n/locale";
import { cn } from "@/lib/utils";

const SEARCH_DELAY_MS = 250;
const NO_OPTIONS: readonly ChoiceMeta[] = [];

/**
 * Searchable picker for a foreign key (WAI-ARIA combobox with a listbox).
 * Options come from `/models/{identity}/fields/{field}/choices`; the value is
 * the target's primary key as a string.
 *
 * Also the list's relation filter (ADR-0032 §3): `leading` options (such as
 * "Empty") come before the choices, and a value changed from outside (the
 * back button) shows `initialLabel`, or the key until a label arrives.
 */
export function RelationPicker({
  id,
  label: fieldLabel,
  identity,
  field,
  value,
  initialLabel,
  nullable,
  disabled = false,
  invalid = false,
  describedBy,
  inputRef,
  placeholder,
  leading = NO_OPTIONS,
  onChange,
}: {
  id: string;
  /** The field's visible label, used to name the clear button. */
  label: string;
  identity: string;
  field: string;
  value: string;
  initialLabel: string | undefined;
  /** Shows the clear button (a nullable field, or a filter that can be removed). */
  nullable: boolean;
  disabled?: boolean;
  invalid?: boolean;
  describedBy?: string | undefined;
  inputRef?: ((element: HTMLElement | null) => void) | undefined;
  placeholder?: string | undefined;
  /** Options shown before the choices while nothing is typed. */
  leading?: readonly ChoiceMeta[];
  /** The chosen key and its label ("" when cleared). */
  onChange: (value: string, label: string) => void;
}) {
  const listId = useId();
  const [label, setLabel] = useState(initialLabel ?? value);
  const [text, setText] = useState(label);
  // What the props were last time, and the key the user chose here: a change
  // of `value` to anything else came from outside and brings its own label.
  const [seen, setSeen] = useState({ value, initialLabel });
  const [chosen, setChosen] = useState<string | null>(null);
  if (seen.value !== value || seen.initialLabel !== initialLabel) {
    setSeen({ value, initialLabel });
    if (value !== chosen) {
      const next = value === "" ? "" : (initialLabel ?? value);
      setChosen(null);
      setLabel(next);
      setText(next);
    }
  }
  const box = useRef<HTMLInputElement | null>(null);
  const attach = useCallback(
    (element: HTMLInputElement | null) => {
      box.current = element;
      inputRef?.(element);
    },
    [inputRef],
  );
  const { t } = useI18n();
  const [query, setQuery] = useState("");
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(-1);
  const choices = useChoices(identity, field, query, open);
  const found = choices.data?.items ?? [];
  // Leading options belong to the unfiltered list: shown while nothing is typed.
  const searching = query !== "" || (text !== label && text.trim() !== "");
  const items = searching ? found : [...leading, ...found];

  useEffect(() => {
    if (!open) return;
    const typed = text === label ? "" : text.trim();
    const timer = setTimeout(() => {
      setQuery(typed);
    }, SEARCH_DELAY_MS);
    return () => {
      clearTimeout(timer);
    };
  }, [text, label, open]);

  const close = () => {
    setOpen(false);
    setActive(-1);
    setText(label);
    setQuery(""); // reopening starts from the full list, not the last search
  };

  const choose = (index: number) => {
    const item = items[index];
    if (item === undefined) return;
    setLabel(item.label);
    setText(item.label);
    setChosen(item.value);
    setOpen(false);
    setActive(-1);
    onChange(item.value, item.label);
  };

  const onKeyDown = (event: KeyboardEvent<HTMLInputElement>) => {
    if (event.key === "ArrowDown") {
      event.preventDefault();
      if (!open) setOpen(true);
      setActive((index) => Math.min(index + 1, items.length - 1));
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      if (!open) setOpen(true);
      setActive((index) => (index < 0 ? items.length - 1 : Math.max(index - 1, 0)));
    } else if ((event.key === "Home" || event.key === "End") && open && items.length > 0) {
      event.preventDefault();
      setActive(event.key === "Home" ? 0 : items.length - 1);
    } else if (event.key === "Enter" && open) {
      event.preventDefault(); // never submit the form while choosing
      choose(active);
    } else if (event.key === "Escape" && open) {
      event.preventDefault();
      close();
    }
  };

  const optionId = (index: number) => `${listId}-option-${String(index)}`;

  return (
    <div className="relative">
      <div className="flex items-center gap-1">
        <Input
          ref={attach}
          id={id}
          role="combobox"
          autoComplete="off"
          aria-autocomplete="list"
          aria-expanded={open}
          aria-controls={listId}
          aria-activedescendant={open && active >= 0 ? optionId(active) : undefined}
          aria-invalid={invalid}
          aria-describedby={describedBy}
          disabled={disabled}
          placeholder={placeholder}
          value={text}
          onChange={(event) => {
            setText(event.target.value);
            setOpen(true);
            setActive(-1);
          }}
          onFocus={() => {
            setOpen(true);
          }}
          onClick={() => {
            setOpen(true);
          }}
          onBlur={close}
          onKeyDown={onKeyDown}
        />
        {nullable && value !== "" && !disabled && (
          <button
            type="button"
            aria-label={t("form.clear", { field: fieldLabel })}
            className="rounded-sm p-1 text-muted-foreground hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
            onClick={() => {
              setLabel("");
              setText("");
              setChosen("");
              onChange("", "");
              // The button goes away: keep the keyboard where it was.
              box.current?.focus();
            }}
          >
            <X aria-hidden className="size-4" />
          </button>
        )}
      </div>
      <div
        hidden={!open}
        className="absolute z-40 mt-1 w-full rounded-md border border-border bg-card text-sm shadow-lg"
      >
        <ul
          id={listId}
          role="listbox"
          aria-label={fieldLabel}
          className="max-h-64 overflow-auto py-1"
        >
          {items.map((item, index) => (
            <li
              key={item.value}
              id={optionId(index)}
              role="option"
              aria-selected={item.value === value}
              className={cn(
                "cursor-pointer px-3 py-1.5",
                index === active && "bg-muted",
                item.value === value && "font-medium",
              )}
              // mousedown, not click: runs before the input's blur closes the list.
              onMouseDown={(event) => {
                event.preventDefault();
                choose(index);
              }}
            >
              {item.label}
            </li>
          ))}
        </ul>
        {open && (
          <p role="status" className="px-3 py-1.5 text-xs text-muted-foreground empty:hidden">
            {choices.isPending
              ? t("common.loading")
              : choices.isError
                ? t("common.couldNotLoadOptions")
                : items.length === 0
                  ? t("common.noMatches")
                  : choices.data.total > found.length
                    ? t("form.showingNarrow", { shown: found.length, total: choices.data.total })
                    : ""}
          </p>
        )}
      </div>
    </div>
  );
}
