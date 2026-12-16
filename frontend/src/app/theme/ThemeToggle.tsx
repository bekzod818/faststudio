import { Monitor, Moon, Sun } from "lucide-react";

import { Button } from "@/components/ui/button";
import { useI18n } from "@/i18n/locale";

import { useTheme, type Theme } from "./theme";

/** Cycles light -> dark -> system (follow the OS) -> light. */
const NEXT: Record<Theme, Theme> = { light: "dark", dark: "system", system: "light" };
const ICON = { light: Sun, dark: Moon, system: Monitor } as const;

export function ThemeToggle() {
  const { theme, setTheme } = useTheme();
  const { t } = useI18n();
  const next = NEXT[theme];
  const Icon = ICON[theme];
  return (
    <Button
      variant="ghost"
      size="icon"
      aria-label={t("app.theme.switch", {
        theme: t(`app.theme.${theme}`),
        next: t(`app.theme.${next}`),
      })}
      title={t("app.theme.label", { theme: t(`app.theme.${theme}`) })}
      onClick={() => {
        setTheme(next);
      }}
    >
      <Icon aria-hidden />
    </Button>
  );
}
