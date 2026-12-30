import type { FieldMeta } from "@/api/contract.gen";
import { testField } from "@/test/fixtures";

import {
  buildBody,
  changedNames,
  fromFormValue,
  initialValues,
  isEditable,
  toFormValue,
} from "./codec";

const f = (overrides: Partial<FieldMeta> & Pick<FieldMeta, "name">) => testField(overrides);

describe("isEditable", () => {
  it("allows create-only keys on create but never on edit", () => {
    const key = f({ name: "code", primary_key: true, create_only: true });
    expect(isEditable(key, "create")).toBe(true);
    expect(isEditable(key, "edit")).toBe(false);
  });

  it("never edits readonly fields", () => {
    expect(isEditable(f({ name: "id", readonly: true }), "create")).toBe(false);
  });

  it("edits writable file and image fields (through uploads)", () => {
    expect(isEditable(f({ name: "photo", type: "image" }), "create")).toBe(true);
    expect(isEditable(f({ name: "manual", type: "file" }), "edit")).toBe(true);
    expect(isEditable(f({ name: "scan", type: "file", readonly: true }), "edit")).toBe(false);
  });
});

describe("file fields", () => {
  const photo = f({ name: "photo", type: "image", nullable: true });
  const required = f({ name: "manual", type: "file", required: true });

  it("reads the stored name, never more", () => {
    expect(toFormValue(photo, { name: "photo.png" })).toEqual({ name: "photo.png", token: null });
    expect(toFormValue(photo, null)).toEqual({ name: null, token: null });
    expect(toFormValue(photo, "hand-written")).toEqual({ name: null, token: null });
  });

  it("sends a new upload's token", () => {
    expect(fromFormValue(photo, { name: "a.png", token: "t1" }, "edit")).toEqual({
      kind: "value",
      value: "t1",
    });
  });

  it("leaves the stored file alone", () => {
    expect(fromFormValue(photo, { name: "a.png", token: null }, "edit")).toEqual({
      kind: "omit",
    });
  });

  it("clears a removed file when the field may be empty", () => {
    const removed = { name: null, token: null };
    expect(fromFormValue(photo, removed, "edit")).toEqual({ kind: "value", value: null });
    expect(fromFormValue(photo, removed, "create")).toEqual({ kind: "omit" });
    expect(fromFormValue(required, removed, "create")).toEqual({
      kind: "error",
      message: "This field is required.",
    });
    expect(fromFormValue({ ...photo, nullable: false }, removed, "edit")).toEqual({
      kind: "error",
      message: "This field is required.",
    });
    expect(fromFormValue(photo, "", "create")).toEqual({ kind: "omit" });
  });

  it("counts a new upload or a removal as a change", () => {
    const start = initialValues([photo], { photo: { name: "a.png" } });
    expect(changedNames({ photo: { name: "a.png", token: null } }, start)).toEqual(new Set());
    expect(changedNames({ photo: { name: "a.png", token: "t" } }, start)).toEqual(
      new Set(["photo"]),
    );
    expect(changedNames({ photo: { name: null, token: null } }, start)).toEqual(new Set(["photo"]));
    const { body } = buildBody(
      [photo],
      { photo: { name: "b.png", token: "t2" } },
      "edit",
      new Set(["photo"]),
    );
    expect(body).toEqual({ photo: "t2" });
  });
});

describe("empty values", () => {
  it("is required when the field is required", () => {
    expect(fromFormValue(f({ name: "t", required: true }), "", "create")).toEqual({
      kind: "error",
      message: "This field is required.",
    });
  });

  it("omits optional fields on create so database defaults apply", () => {
    expect(fromFormValue(f({ name: "t", has_default: true }), "", "create")).toEqual({
      kind: "omit",
    });
  });

  it("clears nullable fields on edit", () => {
    expect(fromFormValue(f({ name: "t", type: "integer", nullable: true }), "", "edit")).toEqual({
      kind: "value",
      value: null,
    });
  });

  it("keeps an empty string for non-nullable text on edit", () => {
    expect(fromFormValue(f({ name: "t" }), "", "edit")).toEqual({ kind: "value", value: "" });
  });

  it("requires a value for non-nullable non-text fields on edit", () => {
    expect(fromFormValue(f({ name: "n", type: "integer" }), " ", "edit").kind).toBe("error");
  });
});

describe("fromFormValue", () => {
  const int = f({ name: "n", type: "integer", min_value: -2147483648, max_value: 2147483647 });

  it.each([
    ["42", 42],
    [" -7 ", -7],
  ])("parses integer %s", (input, value) => {
    expect(fromFormValue(int, input, "create")).toEqual({ kind: "value", value });
  });

  it.each(["1.5", "1e3", "abc", "0x10", "2147483648"])("rejects integer %s", (input) => {
    expect(fromFormValue(int, input, "create").kind).toBe("error");
  });

  it("sends integers beyond 2^53 as exact digit strings", () => {
    const big = f({
      name: "n",
      type: "integer",
      min_value: Number.MIN_SAFE_INTEGER * 1024,
      max_value: Number.MAX_SAFE_INTEGER * 1024,
    });
    expect(fromFormValue(big, "9007199254740993", "create")).toEqual({
      kind: "value",
      value: "9007199254740993",
    });
  });

  it("enforces string length in characters", () => {
    const s = f({ name: "s", max_length: 3 });
    expect(fromFormValue(s, "\u{1F600}\u{1F600}\u{1F600}", "create").kind).toBe("value");
    expect(fromFormValue(s, "abcd", "create")).toEqual({
      kind: "error",
      message: "Use at most 3 characters.",
    });
    expect(fromFormValue(s, "a\u0000", "create").kind).toBe("error");
  });

  it("checks floats in linear time", () => {
    const start = performance.now();
    fromFormValue(f({ name: "x", type: "float" }), `${"1".repeat(30_000)}x`, "create");
    expect(performance.now() - start).toBeLessThan(50);
  });

  it("validates floats", () => {
    const x = f({ name: "x", type: "float" });
    expect(fromFormValue(x, "1.25", "create")).toEqual({ kind: "value", value: 1.25 });
    expect(fromFormValue(x, "Infinity", "create").kind).toBe("error");
    expect(fromFormValue(x, "1,5", "create").kind).toBe("error");
  });

  it("validates decimals against precision and scale and keeps them as strings", () => {
    const d = f({ name: "d", type: "decimal", precision: 5, scale: 2 });
    expect(fromFormValue(d, "123.45", "create")).toEqual({ kind: "value", value: "123.45" });
    expect(fromFormValue(d, "1.234", "create").kind).toBe("error");
    expect(fromFormValue(d, "1234.5", "create").kind).toBe("error");
    // Like pydantic: trailing zeros do not count, ".5" and "+1" are numbers.
    const one = f({ name: "d", type: "decimal", precision: 4, scale: 1 });
    expect(fromFormValue(one, "1.50", "create")).toEqual({ kind: "value", value: "1.50" });
    expect(fromFormValue(one, ".5", "create").kind).toBe("value");
    expect(fromFormValue(one, "+1", "create").kind).toBe("value");
    expect(fromFormValue(one, "999", "create").kind).toBe("value");
    expect(fromFormValue(one, "1000", "create").kind).toBe("error"); // 3 whole digits max
    expect(fromFormValue(one, ".", "create").kind).toBe("error");
    const fraction = f({ name: "d", type: "decimal", precision: 2, scale: 2 });
    expect(fromFormValue(fraction, "0.50", "create").kind).toBe("value");
    expect(fromFormValue(fraction, "1.50", "create").kind).toBe("error");
  });

  // The server's `fits_numeric` cases (tests/unit/query/test_keys.py, #176),
  // applied in the browser so the error shows before submitting (#180).
  describe("fit to the column, as the server checks it", () => {
    const decimal = (precision: number | null, scale: number | null) =>
      f({ name: "d", type: "decimal", precision, scale });

    it.each<[string, number | null, number | null, boolean]>([
      ["12.5", 10, 2, true],
      ["12.50", 10, 2, true],
      ["-12.50", 10, 2, true],
      ["0", 10, 2, true],
      ["0.00", 10, 2, true],
      ["0.00", 4, 0, true], // a zero has no significant digits
      ["-0.000", 5, null, true],
      ["0E+999999", 10, 2, false], // a zero with an exponent no driver binds
      ["0E-999999", null, null, false],
      ["0E+1000", null, null, true],
      ["0E-1001", 10, 2, false],
      ["0." + "0".repeat(1001), null, null, false], // the zero's exponent is -1001
      ["99999999.99", 10, 2, true],
      ["100000000", 10, 2, false], // nine integer digits: overflow
      ["12.501", 10, 2, false], // finer than the scale: rounded
      ["12.500000000000000000000000000001", 10, 2, false], // past 28 digits too
      ["1200", 4, 0, true],
      ["12000", 4, 0, false],
      ["0.001", 4, 3, true],
      ["1E+4", 10, 2, true], // either notation is accepted on writes
      ["1e4", 10, 2, true],
      ["1.25E+1", 4, 1, true], // 12.5
      ["1.255E+1", 4, 1, false], // 12.55
      ["1E+999999", 10, 2, false],
      ["1E-999999", 10, 2, false],
      ["1E+99999999999999999999999", null, null, false],
      ["7", 5, null, true], // no scale: integers only
      ["7.0", 5, null, true], // trailing zeros do not count
      ["7.5", 5, null, false],
      ["7.5", 5, 0, false],
      ["75E-1", 5, null, false],
      ["99999", 5, null, true],
      ["100000", 5, null, false],
      ["1".repeat(1000), null, null, true], // unconstrained: bounded only by sanity
      ["1".repeat(1001), null, null, false],
      ["1".repeat(1000) + "0".repeat(1), null, null, false],
      ["1E+999999", null, null, false],
      ["0." + "1".repeat(1000), null, null, true],
      ["0." + "1".repeat(1001), null, null, false],
    ])("%s in Numeric(%s, %s) fits: %s", (raw, precision, scale, fits) => {
      expect(fromFormValue(decimal(precision, scale), raw, "create").kind).toBe(
        fits ? "value" : "error",
      );
    });

    it("keeps pydantic's decimal_places when a scale comes without a precision", () => {
      const scaleOnly = decimal(null, 2);
      expect(fromFormValue(scaleOnly, "12.50", "create").kind).toBe("value");
      expect(fromFormValue(scaleOnly, "12.501", "create")).toEqual({
        kind: "error",
        message: "Use at most 2 decimal places.",
      });
    });

    it("sends the text as typed", () => {
      expect(fromFormValue(decimal(10, 2), "1E+4", "create")).toEqual({
        kind: "value",
        value: "1E+4",
      });
    });

    it("checks a long run of zeros in linear time", () => {
      // A regex like /0+$/ retries from every zero: quadratic, so this took minutes.
      const raw = `1${"0".repeat(1_000_000)}1`;
      const started = performance.now();
      const parsed = fromFormValue(decimal(null, null), raw, "create");
      expect(performance.now() - started).toBeLessThan(1_000);
      expect(parsed.kind).toBe("error");
    });

    it("refuses malformed exponents and mantissas", () => {
      for (const raw of ["e5", "1e", "1E+", ".e1", "1E1.5", "1EE1", "Infinity", "NaN", "1_000"]) {
        expect(fromFormValue(decimal(null, null), raw, "create")).toEqual({
          kind: "error",
          message: "Enter a number such as 12.50.",
        });
      }
    });

    it("says why a value does not fit", () => {
      const error = (message: string) => ({ kind: "error", message });
      expect(fromFormValue(decimal(5, null), "7.5", "create")).toEqual(
        error("Enter a whole number."),
      );
      expect(fromFormValue(decimal(5, 0), "7.5", "create")).toEqual(error("Enter a whole number."));
      expect(fromFormValue(decimal(5, null), "123456", "create")).toEqual(
        error("Use at most 5 digits before the decimal point."),
      );
      expect(fromFormValue(decimal(10, 2), "12.501", "create")).toEqual(
        error("Use at most 2 decimal places."),
      );
      expect(fromFormValue(decimal(null, null), "1".repeat(1001), "create")).toEqual(
        error("Use at most 1000 digits before the decimal point."),
      );
      expect(fromFormValue(decimal(null, null), "1E-1001", "create")).toEqual(
        error("Use at most 1000 decimal places."),
      );
      expect(fromFormValue(decimal(10, 2), "0E+999999", "create")).toEqual(
        error("Enter a number such as 12.50."),
      );
    });
  });

  it("accepts only declared enum values", () => {
    const e = f({ name: "e", type: "enum", choices: [{ value: "A", label: "A" }] });
    expect(fromFormValue(e, "A", "create")).toEqual({ kind: "value", value: "A" });
    expect(fromFormValue(e, "B", "create").kind).toBe("error");
  });

  it("parses booleans, with a tri-state for nullable ones", () => {
    expect(fromFormValue(f({ name: "b", type: "boolean" }), true, "edit")).toEqual({
      kind: "value",
      value: true,
    });
    const nb = f({ name: "b", type: "boolean", nullable: true });
    expect(fromFormValue(nb, "false", "edit")).toEqual({ kind: "value", value: false });
    expect(fromFormValue(nb, "", "edit")).toEqual({ kind: "value", value: null });
  });

  it("converts local datetimes to UTC for timezone-aware columns", () => {
    const aware = f({ name: "at", type: "datetime", timezone: true });
    const result = fromFormValue(aware, "2026-11-24T10:30", "create");
    expect(result).toEqual({ kind: "value", value: new Date("2026-11-24T10:30").toISOString() });
  });

  it("keeps naive datetimes naive", () => {
    const naive = f({ name: "at", type: "datetime", timezone: false });
    expect(fromFormValue(naive, "2026-11-24T10:30", "create")).toEqual({
      kind: "value",
      value: "2026-11-24T10:30:00",
    });
  });

  it("validates dates, JSON and UUIDs", () => {
    expect(fromFormValue(f({ name: "d", type: "date" }), "2026-02-30x", "create").kind).toBe(
      "error",
    );
    expect(fromFormValue(f({ name: "j", type: "json" }), '{"a": [1]}', "create")).toEqual({
      kind: "value",
      value: { a: [1] },
    });
    expect(fromFormValue(f({ name: "j", type: "json" }), "{oops", "create").kind).toBe("error");
    // JSON numbers the server rejects (and JSON.parse would silently mangle).
    const json = f({ name: "j", type: "json" });
    expect(fromFormValue(json, '{"a": 1e400}', "create")).toEqual({
      kind: "error",
      message: "JSON numbers must be finite.",
    });
    expect(fromFormValue(json, "[9007199254740993]", "create")).toEqual({
      kind: "error",
      message: "JSON integers must be between -9007199254740991 and 9007199254740991.",
    });
    expect(fromFormValue(json, '{"n": 1.5e300, "s": "9007199254740993"}', "create").kind).toBe(
      "value",
    );
    const uuid = f({ name: "u", type: "uuid" });
    expect(fromFormValue(uuid, "3F2504E0-4F89-11D3-9A0C-0305E82C3301", "create")).toEqual({
      kind: "value",
      value: "3f2504e0-4f89-11d3-9a0c-0305e82c3301",
    });
    expect(fromFormValue(uuid, "3f2504e04f8911d39a0c0305e82c3301", "create").kind).toBe("error");
  });

  it("parses foreign keys with the target key type", () => {
    const fk = f({
      name: "team_id",
      type: "foreign_key",
      relation: { target_identity: "teams", target_field: "id", value_type: "integer" },
    });
    expect(fromFormValue(fk, "3", "create")).toEqual({ kind: "value", value: 3 });
    const code = f({
      name: "country",
      type: "foreign_key",
      relation: { target_identity: "countries", target_field: "code", value_type: "string" },
    });
    expect(fromFormValue(code, "KZ", "create")).toEqual({ kind: "value", value: "KZ" });
  });
});

describe("toFormValue / initialValues", () => {
  it("renders wire values for inputs", () => {
    expect(toFormValue(f({ name: "n", type: "integer" }), 5)).toBe("5");
    expect(toFormValue(f({ name: "b", type: "boolean" }), null)).toBe(false);
    expect(toFormValue(f({ name: "b", type: "boolean", nullable: true }), null)).toBe("");
    expect(toFormValue(f({ name: "j", type: "json" }), { a: 1 })).toBe('{\n  "a": 1\n}');
    expect(toFormValue(f({ name: "at", type: "datetime" }), "2026-01-02T03:04:05.123456")).toBe(
      "2026-01-02T03:04:05",
    );
  });

  it("shows timezone-aware datetimes in local time (naive values are UTC)", () => {
    const aware = f({ name: "at", type: "datetime", timezone: true });
    const local = toFormValue(aware, "2026-01-02T03:04:05");
    expect(fromFormValue(aware, local, "edit")).toEqual({
      kind: "value",
      value: "2026-01-02T03:04:05.000Z",
    });
  });

  it("starts create forms from published defaults", () => {
    const fields = [
      f({ name: "active", type: "boolean", default: true, has_default: true }),
      f({ name: "title" }),
    ];
    expect(initialValues(fields, undefined)).toEqual({ active: true, title: "" });
  });
});

describe("buildBody", () => {
  const fields = [
    f({ name: "id", type: "integer", readonly: true }),
    f({ name: "title", required: true }),
    f({ name: "priority", type: "integer", has_default: true }),
  ];

  it("sends editable fields only and collects errors per field", () => {
    expect(buildBody(fields, { id: "9", title: "", priority: "x" }, "create")).toEqual({
      body: {},
      errors: { title: "This field is required.", priority: "Enter a whole number." },
    });
    expect(buildBody(fields, { id: "9", title: "Hi", priority: "" }, "create")).toEqual({
      body: { title: "Hi" },
      errors: {},
    });
  });

  it("sends only changed fields on edit", () => {
    expect(
      buildBody(fields, { id: "9", title: "Hi", priority: "3" }, "edit", new Set(["priority"])),
    ).toEqual({ body: { priority: 3 }, errors: {} });
  });
});

describe("many-to-many fields", () => {
  const tags = testField({
    name: "tags",
    type: "many_to_many",
    max_items: 3,
    default: [],
    has_default: true,
    relation: { target_identity: "tags", target_field: "id", value_type: "integer" },
  });
  const labels = testField({
    name: "labels",
    type: "many_to_many",
    max_items: 500,
    relation: { target_identity: "labels", target_field: "code", value_type: "string" },
  });

  it("are editable unless readonly or truncated on this record", () => {
    expect(isEditable(tags, "create")).toBe(true);
    expect(isEditable(tags, "edit")).toBe(true);
    expect(isEditable({ ...tags, readonly: true }, "edit")).toBe(false);
    expect(isEditable(tags, "edit", new Set(["tags"]))).toBe(false);
    expect(isEditable(labels, "edit", new Set(["tags"]))).toBe(true);
  });

  it("start from the record's keys as strings, or an empty list", () => {
    expect(toFormValue(tags, [1, 2])).toEqual(["1", "2"]);
    expect(toFormValue(tags, ["9007199254740993"])).toEqual(["9007199254740993"]);
    expect(toFormValue(labels, ["red"])).toEqual(["red"]);
    expect(toFormValue(tags, null)).toEqual([]);
    expect(initialValues([tags], undefined)).toEqual({ tags: [] });
  });

  it("send keys in the target's wire type", () => {
    expect(fromFormValue(tags, ["1", "9007199254740993"], "edit")).toEqual({
      kind: "value",
      value: [1, "9007199254740993"],
    });
    expect(fromFormValue(labels, ["red", "1"], "edit")).toEqual({
      kind: "value",
      value: ["red", "1"],
    });
    expect(fromFormValue(tags, [], "edit")).toEqual({ kind: "value", value: [] });
  });

  it("refuse too many keys, repeats and malformed keys", () => {
    expect(fromFormValue(tags, ["1", "2", "3", "4"], "edit")).toEqual({
      kind: "error",
      message: "Choose at most 3.",
    });
    expect(fromFormValue(tags, ["1", "1"], "edit").kind).toBe("error");
    expect(fromFormValue(tags, ["x"], "edit").kind).toBe("error");
  });

  it("are never sent when readonly or truncated, and only when changed on edit", () => {
    const fields = [tags, { ...labels, readonly: true }];
    const values = { tags: ["1"], labels: ["red"] };
    expect(buildBody(fields, values, "create")).toEqual({ body: { tags: [1] }, errors: {} });
    expect(buildBody(fields, values, "edit", new Set(["tags", "labels"]))).toEqual({
      body: { tags: [1] },
      errors: {},
    });
    expect(buildBody(fields, values, "edit", new Set(["tags"]), new Set(["tags"]))).toEqual({
      body: {},
      errors: {},
    });
    expect(buildBody(fields, values, "edit", new Set())).toEqual({ body: {}, errors: {} });
  });
});

describe("changedNames", () => {
  it("lists fields whose value differs from the start, comparing lists by content", () => {
    const initial = { title: "a", active: true, tags: ["1", "2"], none: [] };
    expect(
      changedNames({ title: "a", active: false, tags: ["1", "2"], none: [] }, initial),
    ).toEqual(new Set(["active"]));
    expect(changedNames({ ...initial, tags: ["1"] }, initial)).toEqual(new Set(["tags"]));
    expect(changedNames({ ...initial, none: ["3"] }, initial)).toEqual(new Set(["none"]));
  });
});
