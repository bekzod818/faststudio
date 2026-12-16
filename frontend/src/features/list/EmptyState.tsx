import { Button } from "@/components/ui/button";
import { useI18n } from "@/i18n/locale";

export function EmptyState({
  total,
  filtered,
  plural,
  onClear,
  onFirstPage,
}: {
  total: number;
  filtered: boolean;
  plural: string;
  onClear: () => void;
  onFirstPage: () => void;
}) {
  const { t } = useI18n();
  if (total > 0) {
    return (
      <div className="flex flex-col items-start gap-2 text-muted-foreground">
        <p>{t("list.pastEnd")}</p>
        <Button variant="outline" size="sm" onClick={onFirstPage}>
          {t("common.goToFirstPage")}
        </Button>
      </div>
    );
  }
  if (filtered) {
    return (
      <div className="flex flex-col items-start gap-2 text-muted-foreground">
        <p>{t("list.noMatch", { name: plural })}</p>
        <Button variant="outline" size="sm" onClick={onClear}>
          {t("list.clearFilters")}
        </Button>
      </div>
    );
  }
  return <p className="text-muted-foreground">{t("list.none", { name: plural })}</p>;
}
