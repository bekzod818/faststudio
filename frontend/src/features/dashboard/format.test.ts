import { displayValue, formatBucket, formatNumber } from "./format";

describe("formatNumber", () => {
  it("groups integers in the locale", () => {
    expect(formatNumber(1234567, "en-US")).toBe("1,234,567");
    expect(formatNumber(1234567, "de-DE")).toBe("1.234.567");
    expect(formatNumber(0, "en-US")).toBe("0");
  });

  it("keeps the digits of a float", () => {
    expect(formatNumber(2.125, "en-US")).toBe("2.125");
    expect(formatNumber(0.1, "en-US")).toBe("0.1");
    expect(formatNumber(-3.5, "en-US")).toBe("-3.5");
  });

  it("formats decimal strings without going through a float", () => {
    expect(formatNumber("12345678901234567890.12", "en-US")).toBe("12,345,678,901,234,567,890.12");
    expect(formatNumber("0.10", "en-US")).toBe("0.10");
    expect(formatNumber("-0.50", "en-US")).toBe("-0.50");
    expect(formatNumber("9007199254740993", "en-US")).toBe("9,007,199,254,740,993");
    expect(formatNumber("1234.5", "de-DE")).toBe("1.234,5");
  });

  it("leaves any other string as it is", () => {
    expect(formatNumber("1E+3", "en-US")).toBe("1E+3");
    expect(formatNumber("n/a", "en-US")).toBe("n/a");
  });
});

describe("displayValue", () => {
  it("formats dates in UTC so the day never shifts", () => {
    expect(displayValue("2026-01-02", "en-US")).toEqual({
      text: "Jan 2, 2026",
      dateTime: "2026-01-02",
    });
  });

  it("shows an offset-less datetime as stored", () => {
    const shown = displayValue("2026-01-02T23:30:00", "en-US");
    expect(shown.dateTime).toBe("2026-01-02T23:30:00");
    expect(shown.text).toMatch(/Jan 2, 2026/u);
    expect(shown.text).toMatch(/11:30/u);
  });

  it("converts a datetime with an offset to local time", () => {
    const shown = displayValue("2026-01-02T10:00:00+00:00", "en-US");
    expect(shown.dateTime).toBe("2026-01-02T10:00:00+00:00");
    expect(shown.text).toMatch(/2026/u);
  });

  it("formats numbers and decimal strings", () => {
    expect(displayValue(1500, "en-US")).toEqual({ text: "1,500", dateTime: null });
    expect(displayValue("78.49", "en-US")).toEqual({ text: "78.49", dateTime: null });
  });
});

describe("formatBucket", () => {
  it("formats days and weeks as dates, months as month and year", () => {
    expect(formatBucket("2026-06-15", "day", "long", "en-US")).toBe("Jun 15, 2026");
    expect(formatBucket("2026-06-15", "week", "long", "en-US")).toBe("Jun 15, 2026");
    expect(formatBucket("2026-06-15", "day", "short", "en-US")).toBe("Jun 15");
    expect(formatBucket("2026-06", "month", "long", "en-US")).toBe("Jun 2026");
    expect(formatBucket("2026-01", "month", "short", "en-US")).toBe("Jan 2026");
    expect(formatBucket("0050-01-01", "day", "long", "en-US")).toBe("Jan 1, 50"); // not 1950
  });

  it("returns keys it does not recognise unchanged", () => {
    expect(formatBucket("not a date", "day", "long", "en-US")).toBe("not a date");
    expect(formatBucket("2026-13", "month", "long", "en-US")).toBe("2026-13");
  });
});
