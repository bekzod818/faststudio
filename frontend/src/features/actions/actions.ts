import type { ActionMeta, ModelMeta } from "@/api/contract.gen";
import { inSentence } from "@/features/model/routes";
import { translate } from "@/i18n/locale";
import type { Translator } from "@/i18n/translate";

/**
 * Actions offered for a selection of list rows. Unknown placements (a newer
 * server) are ignored, as the contract asks.
 */
export function bulkActions(model: ModelMeta): ActionMeta[] {
  return model.actions.filter(
    (action) => action.placement === "bulk" || action.placement === "both",
  );
}

/** Actions offered on one record's page. */
export function rowActions(model: ModelMeta): ActionMeta[] {
  return model.actions.filter(
    (action) => action.placement === "row" || action.placement === "both",
  );
}

/** Destructive actions are always confirmed; others only when they ask to be. */
export function needsConfirmation(action: ActionMeta): boolean {
  return action.destructive || action.confirm !== null;
}

/**
 * "3 articles", "1 article": the records an action runs on. The catalog picks
 * the form; a locale whose plurals the host nouns cannot follow leaves them out.
 */
export function countText(
  count: number,
  model: Pick<ModelMeta, "name" | "name_plural">,
  { plural }: Translator = translate(),
): string {
  return plural("actions.records", count, {
    name: inSentence(model.name),
    plural: inSentence(model.name_plural),
  });
}
