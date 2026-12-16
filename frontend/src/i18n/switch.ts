import { useQueryClient } from "@tanstack/react-query";
import { useCallback } from "react";

import { useConfig } from "@/lib/config-context";

import { applyDocument, browserStorage, getLocale, setActiveLocale, storeLocale } from "./locale";
import type { Locale } from "./types";

/**
 * Switch the SPA to `locale` (ADR-0025 §7): remember it, update `<html lang>`
 * and the title, and refetch every query so `/meta`, lists and widgets come
 * back in the new locale. Form values are kept: forms never reset on refetch.
 */
export function useSwitchLocale(): (locale: Locale) => void {
  const config = useConfig();
  const queryClient = useQueryClient();
  return useCallback(
    (locale: Locale) => {
      if (locale === getLocale() || !config.locales.includes(locale)) return;
      storeLocale(locale, browserStorage());
      setActiveLocale(locale);
      applyDocument(locale, config);
      void queryClient.invalidateQueries();
    },
    [config, queryClient],
  );
}
