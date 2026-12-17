import { inSentence, recordKeyOf, routes } from "./routes";

describe("record keys in URLs", () => {
  // Composite keys (ADR-0020) carry %25, %2C and %2F as text; single keys may too.
  const keys = ["7", "1,a%2Fb%2Cc%25", "%2F", "a/b", "50%", "x%252Fy", "é,", "", "1,"];

  it.each(keys)("round-trips %j through a record path", (key) => {
    expect(recordKeyOf(routes.record("members", key))).toBe(key);
  });

  it("ignores a trailing slash and returns null for broken escapes", () => {
    expect(recordKeyOf("/models/members/items/1%2Ca%252Fb/")).toBe("1,a%2Fb");
    expect(recordKeyOf("/models/members/items/%E0%A4%A")).toBeNull();
    expect(recordKeyOf("/models/members")).toBeNull();
  });
});

describe("names inside a sentence", () => {
  it.each([
    ["Users", "users"],
    ["Stock levels", "stock levels"],
    ["Заметки", "заметки"],
    ["Eslatmalar", "eslatmalar"],
    ["Ёлки", "ёлки"],
    ["Oʻquvchilar", "oʻquvchilar"],
    ["Gʻoyalar", "gʻoyalar"],
    ["𐐀𐐨", "𐐨𐐨"],
    ["SKU", "SKU"],
    ["ID", "ID"],
    ["URLs", "URLs"],
    ["iPhone", "iPhone"],
  ])("%s -> %s", (name, expected) => {
    expect(inSentence(name)).toBe(expected);
  });
});
