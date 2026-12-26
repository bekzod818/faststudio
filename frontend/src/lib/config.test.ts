import { DEV_CONFIG, readConfig } from "./config";

function setBlock(content: string | null): void {
  document.getElementById("fs-config")?.remove();
  if (content === null) return;
  const script = document.createElement("script");
  script.type = "application/json";
  script.id = "fs-config";
  script.textContent = content;
  document.head.appendChild(script);
}

describe("readConfig", () => {
  afterEach(() => {
    setBlock(null);
  });

  it("reads the injected config block", () => {
    setBlock(
      JSON.stringify({
        schema_version: "1",
        base_url: "/back-office",
        api_url: "/back-office/api/v1",
        title: "Back Office",
        max_list_offset: 2500,
      }),
    );
    expect(readConfig()).toEqual({
      schemaVersion: "1",
      baseUrl: "/back-office",
      apiUrl: "/back-office/api/v1",
      title: "Back Office",
      maxListOffset: 2500,
      // A v0.5 server sends no locale keys: an English-only admin.
      locale: "en",
      locales: ["en"],
      titles: {},
      // Nor any logo keys: an unbranded admin.
      logoUrl: null,
      logoDarkUrl: null,
      // Nor a sign-in notice (ADR-0031 §1).
      loginNotice: {},
    });
  });

  it("reads the logo URLs (ADR-0026 §5)", () => {
    setBlock(
      JSON.stringify({
        ...valid,
        max_list_offset: 10,
        logo_url: "/proxy/admin/branding/logo.0123456789abcdef.png",
        logo_dark_url: "/proxy/admin/branding/logo-dark.0123456789abcdef.svg",
      }),
    );
    expect(readConfig()).toMatchObject({
      logoUrl: "/proxy/admin/branding/logo.0123456789abcdef.png",
      logoDarkUrl: "/proxy/admin/branding/logo-dark.0123456789abcdef.svg",
    });
  });

  it("reads null logo URLs as no logo", () => {
    setBlock(
      JSON.stringify({ ...valid, max_list_offset: 10, logo_url: null, logo_dark_url: null }),
    );
    expect(readConfig()).toMatchObject({ logoUrl: null, logoDarkUrl: null });
  });

  it("reads the locale keys (ADR-0025 §3)", () => {
    setBlock(
      JSON.stringify({
        ...valid,
        max_list_offset: 10,
        locale: "ru",
        locales: ["uz", "ru", "en"],
        titles: { en: "Shop", ru: "Магазин", uz: "Do'kon" },
      }),
    );
    expect(readConfig()).toMatchObject({
      locale: "ru",
      locales: ["uz", "ru", "en"],
      titles: { en: "Shop", ru: "Магазин", uz: "Do'kon" },
    });
  });

  it("ignores unknown keys, like the server may add later", () => {
    setBlock(JSON.stringify({ ...valid, max_list_offset: 7, future_field: true }));
    expect(readConfig()).toEqual({
      schemaVersion: "1",
      baseUrl: "/a",
      apiUrl: "/a/api/v1",
      title: "t",
      maxListOffset: 7,
      locale: "en",
      locales: ["en"],
      titles: {},
      logoUrl: null,
      logoDarkUrl: null,
      loginNotice: {},
    });
  });

  it("reads the sign-in notice per locale (ADR-0031 §1)", () => {
    setBlock(
      JSON.stringify({
        ...valid,
        max_list_offset: 10,
        locales: ["en", "ru"],
        login_notice: { en: "Demo: viewer / pw\nResets hourly.", ru: "Демо" },
      }),
    );
    expect(readConfig()).toMatchObject({
      loginNotice: { en: "Demo: viewer / pw\nResets hourly.", ru: "Демо" },
    });
  });

  it("falls back to the development config when the block is missing", () => {
    expect(readConfig()).toEqual(DEV_CONFIG);
  });

  const valid = { schema_version: "1", base_url: "/a", api_url: "/a/api/v1", title: "t" };

  it.each([
    JSON.stringify(valid), // no max_list_offset
    JSON.stringify({ ...valid, max_list_offset: 0 }),
    JSON.stringify({ ...valid, max_list_offset: 1.5 }),
    JSON.stringify({ ...valid, max_list_offset: "10000" }),
    "not json",
    JSON.stringify({ schema_version: "2", base_url: "/a", api_url: "/a/api/v1", title: "t" }),
    JSON.stringify({ schema_version: "1", base_url: "//evil", api_url: "/a", title: "t" }),
    JSON.stringify({ schema_version: "1", base_url: "/a", api_url: "https://evil/x", title: "t" }),
    JSON.stringify({ ...valid, max_list_offset: 10, title: "" }),
    JSON.stringify({ ...valid, max_list_offset: 10, base_url: "/a b" }),
    JSON.stringify({ ...valid, max_list_offset: 10, base_url: "/a\\b" }),
    JSON.stringify({ ...valid, max_list_offset: 10, api_url: "/x://y" }),
    JSON.stringify({ ...valid, max_list_offset: 10, api_url: "relative" }),
    JSON.stringify({ ...valid, max_list_offset: 10, title: 5 }),
    JSON.stringify({ ...valid, max_list_offset: -1 }),
    JSON.stringify({ ...valid, max_list_offset: Number.POSITIVE_INFINITY }),
    JSON.stringify({ ...valid, max_list_offset: 1e21 }), // beyond the safe integers, as zod
    JSON.stringify({ ...valid, max_list_offset: 2 ** 53 }),
    JSON.stringify([valid]),
    // Locale keys present but malformed: never guess a language list.
    JSON.stringify({ ...valid, max_list_offset: 10, locale: "de" }),
    JSON.stringify({ ...valid, max_list_offset: 10, locale: 1 }),
    JSON.stringify({ ...valid, max_list_offset: 10, locale: "ru" }), // not in locales
    JSON.stringify({ ...valid, max_list_offset: 10, locales: [] }),
    JSON.stringify({ ...valid, max_list_offset: 10, locales: "en" }),
    JSON.stringify({ ...valid, max_list_offset: 10, locales: ["en", "de"] }),
    JSON.stringify({ ...valid, max_list_offset: 10, locales: ["en", "en"] }),
    JSON.stringify({ ...valid, max_list_offset: 10, titles: [] }),
    JSON.stringify({ ...valid, max_list_offset: 10, titles: null }),
    JSON.stringify({ ...valid, max_list_offset: 10, titles: { de: "x" } }),
    JSON.stringify({ ...valid, max_list_offset: 10, titles: { en: "" } }),
    JSON.stringify({ ...valid, max_list_offset: 10, titles: { en: 1 } }),
    // A sign-in notice present but malformed (ADR-0031 §1).
    JSON.stringify({ ...valid, max_list_offset: 10, login_notice: "text" }),
    JSON.stringify({ ...valid, max_list_offset: 10, login_notice: null }),
    JSON.stringify({ ...valid, max_list_offset: 10, login_notice: ["text"] }),
    JSON.stringify({ ...valid, max_list_offset: 10, login_notice: { de: "x" } }),
    JSON.stringify({ ...valid, max_list_offset: 10, login_notice: { en: "" } }),
    JSON.stringify({ ...valid, max_list_offset: 10, login_notice: { en: 1 } }),
    // Logo keys present but malformed: never load an image from elsewhere.
    JSON.stringify({ ...valid, max_list_offset: 10, logo_url: "https://evil/logo.png" }),
    JSON.stringify({ ...valid, max_list_offset: 10, logo_url: "//evil/logo.png" }),
    JSON.stringify({ ...valid, max_list_offset: 10, logo_url: "logo.png" }),
    JSON.stringify({ ...valid, max_list_offset: 10, logo_url: "data:image/png;base64,AA==" }),
    JSON.stringify({ ...valid, max_list_offset: 10, logo_url: "javascript:alert(1)" }),
    JSON.stringify({ ...valid, max_list_offset: 10, logo_url: "" }),
    JSON.stringify({ ...valid, max_list_offset: 10, logo_url: 1 }),
    JSON.stringify({ ...valid, max_list_offset: 10, logo_url: {} }),
    JSON.stringify({ ...valid, max_list_offset: 10, logo_dark_url: "https://evil/d.svg" }),
    JSON.stringify({ ...valid, max_list_offset: 10, logo_dark_url: "/a b.svg" }),
    JSON.stringify({ ...valid, max_list_offset: 10, logo_dark_url: false }),
    "null",
    '"a string"',
  ])("rejects an invalid block: %s", (content) => {
    setBlock(content);
    expect(() => readConfig()).toThrow(/FastStudio/);
  });
});
