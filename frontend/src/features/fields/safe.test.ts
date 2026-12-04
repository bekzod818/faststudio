import { safeColor, safeHttpUrl, safeMailto, widgetOf } from "./safe";

describe("safeHttpUrl (B3)", () => {
  it.each([
    ["https://example.com/a?b=1#c", "https://example.com/a?b=1#c"],
    ["HTTP://Example.COM", "http://example.com/"],
    ["  https://example.com", "https://example.com/"], // the parser strips spaces: still http(s)
    ["https:\\\\example.com\\x", "https://example.com/x"], // normalized, never the raw string
  ])("links %j as %j", (value, href) => {
    expect(safeHttpUrl(value)).toBe(href);
  });

  it.each([
    "javascript:alert(1)",
    "JaVaScRiPt:alert(1)",
    "\u0001javascript:alert(1)",
    " \tjavascript:alert(1)",
    "java\tscript:alert(1)",
    "java\nscript:alert(1)",
    "data:text/html,<script>alert(1)</script>",
    "vbscript:msgbox(1)",
    "&#106;avascript:alert(1)",
    "//evil.example/path",
    "/relative/path",
    "example.com",
    "ftp://example.com",
    "mailto:a@b.c",
    "https://trusted.example@evil.example/",
    "https://user:pass@example.com/",
    "http://javascript:alert(1)@x/",
    "",
  ])("never links %j", (value) => {
    expect(safeHttpUrl(value)).toBeNull();
  });
});

describe("safeMailto (B3)", () => {
  it("links a strict address", () => {
    expect(safeMailto("ann.lee+tag@example.com")).toBe("mailto:ann.lee%2Btag@example.com");
  });

  it.each([
    "ann@example.com%0D%0ABcc:x@evil.com",
    "ann@example.com?cc=x@evil.com",
    "ann@example.com#x",
    "a@b@c",
    "ann",
    "@example.com",
    "ann@",
    "ann @example.com",
    "ann@exa\u0000mple.com",
    "ann@example.com,bob@example.com",
    "ann@example.com;x",
    "javascript:alert(1)@x",
    "ann@example.com/x",
    "ann@example.com\\x",
  ])("never links %j", (value) => {
    expect(safeMailto(value)).toBeNull();
  });
});

describe("safeColor (B3)", () => {
  it("accepts #rrggbb only", () => {
    expect(safeColor("#a1B2c3")).toBe("#a1B2c3");
    for (const bad of ["red", "#abc", "#abcdefg", "url(x)", "#12345g", "#123456;x"]) {
      expect(safeColor(bad)).toBeNull();
    }
  });
});

describe("widgetOf", () => {
  it("falls back to the default for unknown widgets", () => {
    expect(widgetOf({ widget: "url" })).toBe("url");
    expect(widgetOf({ widget: "slider" })).toBeNull();
    expect(widgetOf({ widget: null })).toBeNull();
    expect(widgetOf({})).toBeNull();
  });
});
