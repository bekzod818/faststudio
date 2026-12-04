// Values that become links or colours (ADR-0019 §11, B3). Everything that
// fails these checks is shown as plain text, never as a link or a style.

/**
 * The normalized `href` of an absolute http(s) URL, or null. Parsed by the
 * WHATWG URL parser without a base: relative and protocol-relative values,
 * `javascript:`, `data:` and any other scheme (whatever its case, controls
 * or whitespace) are refused. URLs with credentials are refused too: in
 * `https://trusted.example@evil.example/` the text names a host the link
 * does not go to.
 */
export function safeHttpUrl(value: string): string | null {
  let url: URL;
  try {
    url = new URL(value);
  } catch {
    return null;
  }
  if (url.protocol !== "http:" && url.protocol !== "https:") return null;
  return url.username === "" && url.password === "" ? url.href : null;
}

// Exactly one "@", nothing that could start another header or URL part.
// eslint-disable-next-line no-control-regex -- control characters are what is refused
const MAIL_FORBIDDEN = /[\s\u0000-\u001f\u007f-\u009f?#%,;:/\\]/u;

/** A `mailto:` href for a strict addr-spec, or null. `%` is refused: no header injection. */
export function safeMailto(value: string): string | null {
  const parts = value.split("@");
  if (parts.length !== 2 || MAIL_FORBIDDEN.test(value)) return null;
  const [local, domain] = parts;
  if (!local || !domain) return null;
  return `mailto:${encodeURIComponent(local)}@${encodeURIComponent(domain)}`;
}

const HEX_COLOR = /^#[0-9a-fA-F]{6}$/u;

/** The value if it is a `#rrggbb` colour (safe to use in a style), else null. */
export function safeColor(value: string): string | null {
  return HEX_COLOR.test(value) ? value : null;
}

/** Widgets the SPA knows; unknown ones fall back to the type's default. */
export const KNOWN_WIDGETS = new Set(["textarea", "email", "url", "tel", "color", "radio", "code"]);

export function widgetOf(field: { widget?: string | null }): string | null {
  const widget = field.widget ?? null;
  return widget !== null && KNOWN_WIDGETS.has(widget) ? widget : null;
}
