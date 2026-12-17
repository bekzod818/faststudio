/** "Users" -> "users" inside a sentence, but keep acronyms ("E2E users"). */
export function inSentence(name: string): string {
  // Any script: "Заметки" and "Eslatmalar" lowercase too; "SKU" and "ID" stay.
  return /^\p{Lu}\p{Ll}/u.test(name) ? name.charAt(0).toLowerCase() + name.slice(1) : name;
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
