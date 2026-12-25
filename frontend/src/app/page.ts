import { useEffect, useRef, type RefObject } from "react";

import { setPageName, useI18n } from "@/i18n/locale";
import { useConfig } from "@/lib/config-context";

/**
 * Name the page in the document title, `<page> · <admin title>` (#155), for
 * as long as the calling component is mounted. Re-applied on a locale switch,
 * so the admin title is always the active locale's.
 */
export function usePageTitle(name: string | null): void {
  const config = useConfig();
  const { locale } = useI18n();
  useEffect(() => {
    setPageName(name, config);
    return () => {
      setPageName(null, config);
    };
  }, [name, config, locale]);
}

/**
 * After an in-app navigation to another page, move focus to the new page's
 * `h1` inside `container`, so screen readers announce it (#156). Not on the
 * first render (the first load, or the first page after signing in), and not
 * when only the query string changes (a list's search, filters, sorting and
 * paging). A page still loading gets focus on its heading once it appears.
 */
export function useHeadingFocus(pathname: string, container: RefObject<HTMLElement | null>): void {
  const shown = useRef(pathname);
  useEffect(() => {
    if (shown.current === pathname) return;
    shown.current = pathname;
    const root = container.current;
    if (root === null) return;
    const focusHeading = (): boolean => {
      const heading = root.querySelector("h1");
      heading?.focus();
      return heading !== null;
    };
    if (focusHeading()) return;
    const observer = new MutationObserver(() => {
      if (focusHeading()) observer.disconnect();
    });
    observer.observe(root, { childList: true, subtree: true });
    return () => {
      observer.disconnect();
    };
  }, [pathname, container]);
}
