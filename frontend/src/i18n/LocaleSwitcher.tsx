import { NativeSelect } from "@/components/ui/native-select";
import { useConfig } from "@/lib/config-context";
import { cn } from "@/lib/utils";

import { LOCALE_NAMES, useI18n } from "./locale";
import { useSwitchLocale } from "./switch";

/** The language picker; rendered only when the admin has several locales. */
export function LocaleSwitcher({ className }: { className?: string }) {
  const { locales } = useConfig();
  const { t, locale } = useI18n();
  const switchLocale = useSwitchLocale();
  if (locales.length < 2) return null;
  return (
    <NativeSelect
      aria-label={t("app.language")}
      className={cn("w-auto", className)}
      value={locale}
      onChange={(event) => {
        const chosen = locales.find((candidate) => candidate === event.target.value);
        if (chosen !== undefined) switchLocale(chosen);
      }}
    >
      {locales.map((candidate) => (
        <option key={candidate} value={candidate} lang={candidate}>
          {LOCALE_NAMES[candidate]}
        </option>
      ))}
    </NativeSelect>
  );
}
