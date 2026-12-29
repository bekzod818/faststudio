import type { FieldMeta } from "@/api/contract.gen";
import { testField } from "@/test/fixtures";

import {
  boundToInput,
  boundsInOrder,
  dateTimeToWire,
  inputToBound,
  localOffset,
  validBound,
  validRelationValue,
  wireToDateTimeInput,
} from "./filters";

const aware = testField({ name: "created_at", type: "datetime", timezone: true });
const naive = testField({ name: "stamped", type: "datetime", timezone: false });
const day = testField({ name: "due", type: "date" });
const integer = testField({ name: "qty", type: "integer", min_value: -10, max_value: 1000 });
const decimal = testField({ name: "price", type: "decimal", precision: 10, scale: 2 });
const float = testField({ name: "ratio", type: "float" });

/** Runs `body` with the process in another time zone (Node re-reads TZ on assignment). */
function inZone(zone: string, body: () => void) {
  vi.stubEnv("TZ", zone);
  try {
    body();
  } finally {
    vi.unstubAllEnvs();
  }
}

describe("localOffset", () => {
  it("formats the browser's offset for a local time as ±hh:mm", () => {
    // vitest runs in Asia/Tashkent (UTC+5, no DST).
    expect(localOffset(new Date(2026, 0, 15, 9, 0))).toBe("+05:00");
    inZone("UTC", () => {
      expect(localOffset(new Date(2026, 0, 15, 9, 0))).toBe("+00:00");
    });
    inZone("Asia/Kolkata", () => {
      expect(localOffset(new Date(2026, 0, 15, 9, 0))).toBe("+05:30");
    });
    inZone("America/New_York", () => {
      expect(localOffset(new Date(2026, 0, 15, 9, 0))).toBe("-05:00");
      expect(localOffset(new Date(2026, 6, 15, 9, 0))).toBe("-04:00");
    });
  });
});

describe("dateTimeToWire", () => {
  it("sends local time with its offset for aware columns", () => {
    expect(dateTimeToWire("2026-01-06T09:00", "gte", true)).toBe("2026-01-06T09:00+05:00");
  });

  it("sends the end of the chosen minute for the 'to' bound", () => {
    expect(dateTimeToWire("2026-01-06T09:00", "lte", true)).toBe(
      "2026-01-06T09:00:59.999999+05:00",
    );
    expect(dateTimeToWire("2026-01-06T09:00", "lte", false)).toBe("2026-01-06T09:00:59.999999");
  });

  it("sends wall-clock time without an offset for naive columns", () => {
    expect(dateTimeToWire("2026-01-06T09:00", "gte", false)).toBe("2026-01-06T09:00");
    // Seconds from a browser that shows them are dropped: inputs have minute precision.
    expect(dateTimeToWire("2026-01-06T09:00:42", "gte", false)).toBe("2026-01-06T09:00");
  });

  it("uses the offset in force on the chosen day across DST (fixed dates)", () => {
    inZone("Europe/Berlin", () => {
      expect(dateTimeToWire("2026-01-15T09:00", "gte", true)).toBe("2026-01-15T09:00+01:00");
      expect(dateTimeToWire("2026-07-15T09:00", "gte", true)).toBe("2026-07-15T09:00+02:00");
      // 02:30 on 2026-10-25 happens twice; the browser picks the first (summer) one.
      expect(dateTimeToWire("2026-10-25T02:30", "gte", true)).toBe("2026-10-25T02:30+02:00");
      expect(dateTimeToWire("2026-10-25T03:30", "lte", true)).toBe(
        "2026-10-25T03:30:59.999999+01:00",
      );
      // 02:30 on 2026-03-29 does not exist: the instant the browser picks is
      // sent with its own wall clock and offset (03:30+02:00 = 01:30Z).
      expect(dateTimeToWire("2026-03-29T02:30", "gte", true)).toBe("2026-03-29T03:30+02:00");
    });
  });

  it.each(["", "2026-02-30T09:00", "2026-01-06", "2026-01-06T24:00", "junk", "0000-01-01T00:00"])(
    "refuses %j",
    (input) => {
      expect(dateTimeToWire(input, "gte", true)).toBeNull();
      expect(dateTimeToWire(input, "gte", false)).toBeNull();
    },
  );
});

describe("wireToDateTimeInput", () => {
  it("shows an aware value in the browser's time zone", () => {
    expect(wireToDateTimeInput("2026-01-06T04:00Z", true)).toBe("2026-01-06T09:00");
    expect(wireToDateTimeInput("2026-01-06T09:00+05:00", true)).toBe("2026-01-06T09:00");
    expect(wireToDateTimeInput("2026-01-06T09:00:59.999999+05:00", true)).toBe("2026-01-06T09:00");
    // No offset on an aware column means UTC (the server's rule).
    expect(wireToDateTimeInput("2026-01-06T04:00", true)).toBe("2026-01-06T09:00");
    // A link made in another zone opens in this one.
    expect(wireToDateTimeInput("2026-01-06T02:30-01:30", true)).toBe("2026-01-06T09:00");
  });

  it("shows a naive value as typed", () => {
    expect(wireToDateTimeInput("2026-01-06T09:00:59.999999", false)).toBe("2026-01-06T09:00");
  });

  it("round-trips through DST in Berlin", () => {
    inZone("Europe/Berlin", () => {
      for (const local of ["2026-10-25T02:30", "2026-10-25T03:30", "2026-07-01T00:00"]) {
        const wire = dateTimeToWire(local, "lte", true);
        expect(wire).not.toBeNull();
        expect(wireToDateTimeInput(wire ?? "", true)).toBe(local);
      }
      // The second 02:30 (winter time) is shown as 02:30 too.
      expect(wireToDateTimeInput("2026-10-25T02:30+01:00", true)).toBe("2026-10-25T02:30");
    });
  });
});

describe("validBound", () => {
  it.each([
    ["date_range", day, "2026-01-31", true],
    ["date_range", day, "2026-02-30", false],
    ["date_range", day, "2026-1-31", false],
    ["date_range", day, "2026-01-31T00:00", false],
    ["datetime_range", aware, "2026-01-06T09:00", true],
    ["datetime_range", aware, "2026-01-06T09:00:59.999999+05:00", true],
    ["datetime_range", aware, "2026-01-06T09:00Z", true],
    ["datetime_range", aware, "2026-01-06", false],
    ["datetime_range", aware, "2026-01-06T09:00:59.9999999", false],
    ["datetime_range", aware, "2026-01-06T09:00 05:00", false], // a raw `+` decoded as a space
    ["datetime_range", naive, "2026-01-06T09:00", true],
    ["datetime_range", naive, "2026-01-06T09:00+05:00", false],
    ["datetime_range", naive, "2026-01-06T09:00Z", false],
    ["number_range", integer, "12", true],
    ["number_range", integer, "-10", true],
    ["number_range", integer, "-11", false],
    ["number_range", integer, "1001", false],
    ["number_range", integer, "12.5", false],
    ["number_range", decimal, "12.50", true],
    ["number_range", decimal, "-0.5", true],
    ["number_range", float, "1e3", false],
    ["number_range", float, ".5", false],
    ["number_range", float, "5.", false],
    ["number_range", float, "+5", false],
    ["number_range", float, "1".repeat(41), false],
    ["number_range", float, "1".repeat(40), true],
  ] as const)("%s %s %j -> %s", (kind, field: FieldMeta, raw, ok) => {
    expect(validBound(kind, field, raw)).toBe(ok);
  });

  it("refuses an aware bound whose UTC instant is outside years 1-9999, as the server", () => {
    expect(validBound("datetime_range", aware, "0001-01-01T00:30+01:00")).toBe(false);
    expect(validBound("datetime_range", aware, "9999-12-31T23:30-01:00")).toBe(false);
    expect(validBound("datetime_range", aware, "0001-01-01T01:00+01:00")).toBe(true);
    expect(validBound("datetime_range", aware, "9999-12-31T22:59:59.999999-01:00")).toBe(true);
    expect(validBound("datetime_range", aware, "0001-01-01T00:00")).toBe(true); // UTC
    expect(validBound("datetime_range", aware, "9999-12-31T23:59:59.999999Z")).toBe(true);
    // Naive columns compare the wall clock: no conversion, so no overflow.
    expect(validBound("datetime_range", naive, "0001-01-01T00:00")).toBe(true);
  });

  it("caps datetimes at 40 characters", () => {
    expect(validBound("datetime_range", aware, "2026-01-06T09:00:59.999999+05:00")).toBe(true);
    expect(validBound("datetime_range", aware, `2026-01-06T09:00${" ".repeat(30)}`)).toBe(false);
  });
});

describe("boundsInOrder", () => {
  it("compares numbers exactly, not as floats", () => {
    expect(boundsInOrder("number_range", { gte: "2", lte: "10" })).toBe(true);
    expect(boundsInOrder("number_range", { gte: "10", lte: "2" })).toBe(false);
    expect(boundsInOrder("number_range", { gte: "-3", lte: "-2.5" })).toBe(true);
    expect(boundsInOrder("number_range", { gte: "-2.5", lte: "-3" })).toBe(false);
    expect(boundsInOrder("number_range", { gte: "0.10", lte: "0.1" })).toBe(true);
    expect(
      boundsInOrder("number_range", {
        gte: "12345678901234567890.000000000000000002",
        lte: "12345678901234567890.000000000000000001",
      }),
    ).toBe(false);
    expect(boundsInOrder("number_range", { gte: "-0", lte: "0" })).toBe(true);
  });

  it("compares dates and datetimes as the server does", () => {
    expect(boundsInOrder("date_range", { gte: "2026-01-02", lte: "2026-01-01" })).toBe(false);
    expect(boundsInOrder("date_range", { gte: "2026-01-01", lte: "2026-01-01" })).toBe(true);
    // Aware: instants (09:00+05:00 is 04:00Z, before 08:00Z).
    expect(
      boundsInOrder("datetime_range", {
        gte: "2026-01-06T09:00+05:00",
        lte: "2026-01-06T08:00Z",
      }),
    ).toBe(true);
    expect(
      boundsInOrder("datetime_range", {
        gte: "2026-01-06T09:00:59.999999",
        lte: "2026-01-06T09:00:59.999998",
      }),
    ).toBe(false);
    expect(
      boundsInOrder("datetime_range", { gte: "2026-01-06T10:00", lte: "2026-01-06T09:59" }),
    ).toBe(false);
  });

  it("compares datetimes to the microsecond far from 1970 too", () => {
    // Microseconds since 1970 pass 2^53 after the year 2255: not a float compare.
    expect(
      boundsInOrder("datetime_range", {
        gte: "9999-12-31T23:59:59.999999",
        lte: "9999-12-31T23:59:59.999998",
      }),
    ).toBe(false);
    expect(
      boundsInOrder("datetime_range", {
        gte: "0001-01-01T00:00:00.000001",
        lte: "0001-01-01T00:00",
      }),
    ).toBe(false);
    expect(
      boundsInOrder("datetime_range", {
        gte: "9999-12-31T23:59:59.999998",
        lte: "9999-12-31T23:59:59.999999",
      }),
    ).toBe(true);
  });

  it("accepts a single bound", () => {
    expect(boundsInOrder("date_range", { gte: "2026-01-02" })).toBe(true);
    expect(boundsInOrder("date_range", {})).toBe(true);
  });
});

describe("inputToBound / boundToInput", () => {
  it("treats an empty input as no bound", () => {
    expect(inputToBound("number_range", decimal, "gte", "  ")).toEqual({ ok: true, value: null });
  });

  it("explains a value it cannot send", () => {
    expect(inputToBound("number_range", integer, "gte", "1.5")).toEqual({
      ok: false,
      message: "Enter a whole number.",
    });
    expect(inputToBound("number_range", integer, "gte", "5000")).toEqual({
      ok: false,
      message: "Use a value of at most 1000.",
    });
    expect(inputToBound("number_range", integer, "gte", "-50")).toEqual({
      ok: false,
      message: "Use a value of at least -10.",
    });
    expect(inputToBound("number_range", decimal, "gte", "1e3")).toEqual({
      ok: false,
      message: "Enter a number.",
    });
    expect(inputToBound("date_range", day, "gte", "2026-02-30")).toEqual({
      ok: false,
      message: "Enter a date.",
    });
    expect(inputToBound("datetime_range", aware, "lte", "nope")).toEqual({
      ok: false,
      message: "Enter a date and time.",
    });
  });

  it("converts inputs to wire values and back", () => {
    expect(inputToBound("number_range", decimal, "gte", " 12.5 ")).toEqual({
      ok: true,
      value: "12.5",
    });
    expect(inputToBound("date_range", day, "lte", "2026-01-31")).toEqual({
      ok: true,
      value: "2026-01-31",
    });
    expect(inputToBound("datetime_range", aware, "lte", "2026-01-06T09:00")).toEqual({
      ok: true,
      value: "2026-01-06T09:00:59.999999+05:00",
    });
    expect(boundToInput("datetime_range", aware, "2026-01-06T04:00Z")).toBe("2026-01-06T09:00");
    expect(boundToInput("date_range", day, "2026-01-31")).toBe("2026-01-31");
    expect(boundToInput("number_range", decimal, "12.5")).toBe("12.5");
    expect(boundToInput("number_range", decimal, undefined)).toBe("");
  });
});

describe("validRelationValue", () => {
  const team = testField({
    name: "team_id",
    type: "foreign_key",
    nullable: true,
    relation: { target_identity: "teams", target_field: "id", value_type: "integer" },
  });
  const owner = testField({
    name: "owner",
    type: "foreign_key",
    relation: { target_identity: "users", target_field: "username", value_type: "string" },
  });

  it("accepts keys of the target's type and null when nullable", () => {
    expect(validRelationValue(team, "12")).toBe(true);
    expect(validRelationValue(team, "null")).toBe(true);
    expect(validRelationValue(team, "x")).toBe(false);
    expect(validRelationValue(team, "1.5")).toBe(false);
    expect(validRelationValue(team, "")).toBe(false);
    expect(validRelationValue(owner, "ann")).toBe(true);
    expect(validRelationValue(owner, "a\u0000b")).toBe(false);
    expect(validRelationValue(owner, "")).toBe(false);
  });

  it("keeps integer keys within the column's range", () => {
    const small = testField({
      name: "team_id",
      type: "foreign_key",
      min_value: -32768,
      max_value: 32767,
      relation: { target_identity: "teams", target_field: "id", value_type: "integer" },
    });
    expect(validRelationValue(small, "32767")).toBe(true);
    expect(validRelationValue(small, "-32768")).toBe(true);
    expect(validRelationValue(small, "32768")).toBe(false);
    expect(validRelationValue(small, "-32769")).toBe(false);
  });

  it("takes decimal keys in plain notation of at most 40 characters, as the server", () => {
    const lot = testField({
      name: "lot",
      type: "foreign_key",
      relation: { target_identity: "lots", target_field: "ref", value_type: "decimal" },
    });
    expect(validRelationValue(lot, "12.5")).toBe(true);
    expect(validRelationValue(lot, "-0.001")).toBe(true);
    expect(validRelationValue(lot, "9".repeat(40))).toBe(true);
    expect(validRelationValue(lot, "9".repeat(41))).toBe(false);
    expect(validRelationValue(lot, "1E+999999")).toBe(false);
    expect(validRelationValue(lot, "1e2")).toBe(false);
    expect(validRelationValue(lot, "NaN")).toBe(false);
    expect(validRelationValue(lot, "+1")).toBe(false);
  });
});
