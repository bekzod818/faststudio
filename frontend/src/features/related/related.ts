import type { ModelMeta, RelatedMeta } from "@/api/contract.gen";

/** Rows per page in a related panel (ADR-0021 §5). */
export const PANEL_PAGE_SIZE = 10;

/** The `related_to` value naming a parent's panel: `<parent identity>.<relationship>`. */
export function relatedTo(parent: ModelMeta, panel: RelatedMeta): string {
  return `${parent.identity}.${panel.name}`;
}

/** Location state of the panel's "Add" link: the parent page is the previous entry. */
export const FROM_PANEL = { fromPanel: true } as const;

export function cameFromPanel(state: unknown): boolean {
  return typeof state === "object" && state !== null && "fromPanel" in state;
}

/** The child's create page, prefilled for one parent (ADR-0021 §5). */
export function createChildPath(
  createPath: string,
  parent: ModelMeta,
  panel: RelatedMeta,
  parentKey: string,
): string {
  const query = new URLSearchParams({ related_to: relatedTo(parent, panel), parent: parentKey });
  return `${createPath}?${query.toString()}`;
}

export interface ParentLink {
  parent: ModelMeta;
  panel: RelatedMeta;
  key: string;
}

/**
 * Resolve `?related_to=…&parent=…` on a child's create page against `/meta`.
 * Returns null unless the pair names a panel of a viewable parent whose
 * child is this model.
 */
export function parentLink(
  search: URLSearchParams,
  child: ModelMeta,
  models: ModelMeta[],
): ParentLink | null {
  const related = search.get("related_to");
  const key = search.get("parent");
  if (related === null || key === null) return null;
  const dot = related.indexOf(".");
  if (dot <= 0) return null;
  const parent = models.find((model) => model.identity === related.slice(0, dot));
  const panel = parent?.related.find(
    (entry) => entry.name === related.slice(dot + 1) && entry.target_identity === child.identity,
  );
  return parent === undefined || panel === undefined ? null : { parent, panel, key };
}
