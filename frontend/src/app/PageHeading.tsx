import { usePageTitle } from "@/app/page";
import { cn } from "@/lib/utils";

/**
 * A page's `h1`. It names the page in the document title, and it can take
 * focus from script only (`tabIndex={-1}`): after an in-app navigation the
 * layout moves focus here, so screen readers announce the new page (#156).
 * Not a control, so it shows no focus ring.
 */
export function PageHeading({ children, className }: { children: string; className?: string }) {
  usePageTitle(children);
  return (
    <h1 tabIndex={-1} className={cn("text-2xl font-semibold focus:outline-none", className)}>
      {children}
    </h1>
  );
}
