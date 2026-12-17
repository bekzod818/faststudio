/** "Users" -> "users" inside a sentence, but keep acronyms ("E2E users"). */
export function inSentence(name: string): string {
  // Any script: "Заметки", "Eslatmalar" and "Oʻquvchilar" (ʻ is a modifier
  // letter) lowercase too; "SKU" and "ID" stay. Split by code point, not unit.
  if (!/^\p{Lu}[\p{Ll}\p{Lm}]/u.test(name)) return name;
  const [first = "", ...rest] = name;
  return first.toLowerCase() + rest.join("");
}

/** App routes of a model; identities and keys are always URL-encoded. */
export const routes = {
  list: (identity: string) => `/models/${encodeURIComponent(identity)}`,
  create: (identity: string) => `/models/${encodeURIComponent(identity)}/new`,
  record: (identity: string, pk: string) =>
    `/models/${encodeURIComponent(identity)}/items/${encodeURIComponent(pk)}`,
};

/**
 * The record key of a `/models/:identity/items/:pk` path, decoded exactly once.
 *
 * React Router decodes `%2F` in params a second time, so a key containing the
 * text "%2F" (escaped composite keys, ADR-0020) would arrive as "/" and open
 * another record. Returns `null` when the path has no key or a broken escape.
 */
export function recordKeyOf(pathname: string): string | null {
  const match = /\/items\/([^/]*)\/?$/u.exec(pathname);
  if (match === null) return null;
  try {
    return decodeURIComponent(match[1] ?? "");
  } catch {
    return null;
  }
}
