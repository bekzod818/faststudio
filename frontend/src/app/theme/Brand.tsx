import { useState } from "react";

import { useConfig } from "@/lib/config-context";
import { cn } from "@/lib/utils";

import { useTheme } from "./theme";

/**
 * The theme's logo for the current mode (ADR-0026 §5): the dark logo while
 * the dark class is on, else the logo; null without one, or once the file
 * failed to load (each file gets its own chance).
 */
function useLogo(): { src: string; onError: () => void } | null {
  const { logoUrl, logoDarkUrl } = useConfig();
  const { resolved } = useTheme();
  const [failed, setFailed] = useState<ReadonlySet<string>>(() => new Set());
  const src = resolved === "dark" && logoDarkUrl !== null ? logoDarkUrl : logoUrl;
  if (src === null || failed.has(src)) return null;
  return {
    src,
    onError: () => {
      setFailed((previous) => new Set(previous).add(src));
    },
  };
}

/**
 * The admin title, with the theme's logo before it when there is one.
 *
 * The logo's `alt` is the title (ADR-0026 §5). The visible title beside it
 * is then hidden from assistive technology, so the link or heading around
 * them is named once ("Acme", not "Acme Acme"). Without a logo, or when it
 * fails to load, only the title text is rendered, exactly as before themes.
 */
export function Brand({ title, logoClassName }: { title: string; logoClassName: string }) {
  const logo = useLogo();
  if (logo === null) return title;
  return (
    <span className="inline-flex items-center gap-2">
      <img
        src={logo.src}
        alt={title}
        className={cn("w-auto max-w-48 shrink-0 object-contain", logoClassName)}
        decoding="async"
        onError={logo.onError}
      />
      <span aria-hidden="true">{title}</span>
    </span>
  );
}
