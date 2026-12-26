import { ShieldCheck } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { useI18n } from "@/i18n/locale";

/** Marks a protected account (ADR-0031 §2): the server refuses changes to it. */
export function ProtectedBadge() {
  const { t } = useI18n();
  return (
    <Badge className="gap-1 whitespace-nowrap">
      <ShieldCheck aria-hidden className="size-3.5" />
      {t("account.protected")}
    </Badge>
  );
}
