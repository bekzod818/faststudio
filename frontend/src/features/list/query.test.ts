import type { FilterMeta, ModelMeta } from "@/api/contract.gen";
import { testField, testModel } from "@/test/fixtures";

import {
  MAX_SEARCH_LENGTH,
  activeFilterCount,
  effectiveOrdering,
  filterValue,
  filterValues,
  lastReachablePage,
  nextOrdering,
  parseListQuery,
  selectFilters,
  shownFilters,
  toApiParams,
  toSearchParams,
} from "./query";

const model: ModelMeta = testModel(); // page_size 2
const CAP = 10_000;

function parse(search: string, cap = CAP) {
  return parseListQuery(new URLSearchParams(search), model, cap);
}

// A page is reachable iff its OFFSET, (page - 1) * pageSize, is < maxListOffset.
// Same vectors as the server (tests/unit/query/test_params.py).
describe("lastReachablePage", () => {
  it.each([
    [10_000, 25, 400],
    [10_000, 30, 334],
    [10_000, 20, 500],
    [10_000, 100, 100],
    [100, 25, 4],
    [1, 25, 1],
    [10_000_000, 1, 10_000_000],
  ])("cap %i, page size %i -> page %i", (cap, pageSize, last) => {
    expect(lastReachablePage(cap, pageSize)).toBe(last);
    expect((last - 1) * pageSize).toBeLessThan(cap);
    expect(last * pageSize).toBeGreaterThanOrEqual(cap);
  });
});

describe("parseListQuery", () => {
  it("defaults to page 1 with nothing applied", () => {
    expect(parse("")).toEqual({ page: 1, q: "", ordering: [], filters: {}, ranges: {} });
  });

  it("reads valid values", () => {
    expect(
      parse("page=3&q=%20ann%20&ordering=-email,id&filter[is_active]=false&filter[status]=DONE"),
    ).toEqual({
      page: 3,
      q: "ann",
      ordering: ["-email", "id"],
      filters: { is_active: "false", status: "DONE" },
      ranges: {},
    });
  });

  it.each(["0", "-1", "1.5", "abc", "1e3", "9999999999", ""])("drops page=%s", (page) => {
    expect(parse(`page=${page}`).page).toBe(1);
  });

  it("clamps a page past the offset cap to the last reachable page", () => {
    // page_size 2, cap 9: offsets 0..8 are reachable, so pages 1..5.
    expect(parse("page=5", 9).page).toBe(5);
    expect(parse("page=6", 9).page).toBe(5);
    expect(parse("page=999999", 9).page).toBe(5);
  });

  it("counts search length in characters, not UTF-16 units", () => {
    const emoji = "\u{1F600}".repeat(MAX_SEARCH_LENGTH);
    expect(parse(`q=${encodeURIComponent(emoji)}`).q).toBe(emoji);
  });

  it("ignores inherited object keys as filter names", () => {
    const tricky = testModel({
      list_filter: [{ field: "constructor", kind: "boolean", choices: [] }],
    });
    const query = parseListQuery(new URLSearchParams(""), tricky, CAP);
    expect(filterValue(query, "constructor")).toBe("");
    expect(
      parseListQuery(new URLSearchParams("filter[toString]=true"), tricky, CAP).filters,
    ).toEqual({});
  });

  it("skips filter kinds it does not render (forward compatibility)", () => {
    const ranged = testModel({
      list_filter: [
        { field: "is_active", kind: "boolean", choices: [] },
        { field: "team_id", kind: "relation", choices: [] },
        // A kind a newer server might add: skipped, never an error.
        { field: "score", kind: "histogram", choices: [] } as unknown as FilterMeta,
      ],
    });
    expect(selectFilters(ranged).map((f) => f.field)).toEqual(["is_active"]);
    expect(shownFilters(ranged).map((f) => f.field)).toEqual(["is_active", "team_id"]);
    expect(filterValues(ranged, "team_id")).toEqual([]); // not a select
    const search = new URLSearchParams(
      "filter[is_active]=true&filter[score]=1&filter[score][gte]=1",
    );
    expect(parseListQuery(search, ranged, CAP).filters).toEqual({ is_active: "true" });
    expect(parseListQuery(search, ranged, CAP).ranges).toEqual({});
  });

  it("drops a search that is too long or has control characters", () => {
    expect(parse(`q=${"a".repeat(MAX_SEARCH_LENGTH + 1)}`).q).toBe("");
    expect(parse("q=a%00b").q).toBe("");
    expect(parse("q=a%E2%80%AEb").q).toBe("");
  });

  it("ignores search when the model has no search fields", () => {
    const plain = { ...model, search_fields: [] };
    expect(parseListQuery(new URLSearchParams("q=x"), plain, CAP).q).toBe("");
  });

  it("keeps only sortable, unique fields, at most five", () => {
    expect(parse("ordering=secret,-email,email,,id").ordering).toEqual(["-email", "id"]);
    const many = { ...model, sortable_fields: ["a", "b", "c", "d", "e", "f"] };
    expect(parseListQuery(new URLSearchParams("ordering=a,b,c,d,e,f"), many, CAP).ordering).toEqual(
      ["a", "b", "c", "d", "e"],
    );
  });

  it("keeps only declared filters with allowed values", () => {
    expect(
      parse("filter[is_active]=yes&filter[status]=NOPE&filter[email]=x&filter[__proto__]=1")
        .filters,
    ).toEqual({});
  });

  it("accepts null only for nullable filter fields", () => {
    expect(parse("filter[status]=null").filters).toEqual({ status: "null" });
    expect(parse("filter[is_active]=null").filters).toEqual({});
  });
});

describe("toSearchParams / toApiParams", () => {
  it("round-trips and omits defaults", () => {
    const query = parse("page=2&q=ann&ordering=-email&filter[status]=DONE");
    expect(parseListQuery(toSearchParams(query), model, CAP)).toEqual(query);
    expect(
      toSearchParams({ page: 1, q: "", ordering: [], filters: {}, ranges: {} }).toString(),
    ).toBe("");
  });

  it("builds API parameters", () => {
    expect(toApiParams(parse("page=2&q=ann&ordering=-email,id&filter[is_active]=true"))).toEqual({
      page: 2,
      q: "ann",
      ordering: "-email,id",
      "filter[is_active]": "true",
    });
    expect(toApiParams(parse(""))).toEqual({ page: 1 });
  });
});

describe("ordering helpers", () => {
  it("cycles a column: ascending, descending, default", () => {
    expect(nextOrdering([], "email", ["-id"])).toEqual(["email"]);
    expect(nextOrdering(["email"], "email", ["-id"])).toEqual(["-email"]);
    expect(nextOrdering(["-email"], "email", ["-id"])).toEqual([]);
    expect(nextOrdering(["-email"], "id", ["-id"])).toEqual(["id"]);
  });

  it("changes the view on the first click of the default sort column", () => {
    // Default ascending: id -> -id -> default.
    expect(nextOrdering([], "id", ["id"])).toEqual(["-id"]);
    expect(nextOrdering(["-id"], "id", ["id"])).toEqual([]);
    // Default descending: -id -> id -> default (never an explicit copy of it).
    expect(nextOrdering([], "id", ["-id"])).toEqual(["id"]);
    expect(nextOrdering(["id"], "id", ["-id"])).toEqual([]);
  });

  it("falls back to the model ordering", () => {
    expect(effectiveOrdering([], model)).toEqual(["-id"]);
    expect(effectiveOrdering(["email"], model)).toEqual(["email"]);
  });
});

describe("relation and range filters (ADR-0032)", () => {
  const filtered = testModel({
    list_filter: [
      { field: "team_id", kind: "relation", choices: [] },
      { field: "owner_id", kind: "relation", choices: [] },
      { field: "due", kind: "date_range", choices: [] },
      { field: "created_at", kind: "datetime_range", choices: [] },
      { field: "stamped", kind: "datetime_range", choices: [] },
      { field: "price", kind: "number_range", choices: [] },
      { field: "qty", kind: "number_range", choices: [] },
    ],
    fields: [
      ...testModel().fields,
      testField({
        // A target that is not registered (or not viewable): no picker.
        name: "owner_id",
        type: "foreign_key",
        relation: { target_identity: null, target_field: null, value_type: "integer" },
      }),
      testField({ name: "due", type: "date" }),
      testField({ name: "created_at", type: "datetime", timezone: true }),
      testField({ name: "stamped", type: "datetime", timezone: false }),
      testField({ name: "price", type: "decimal" }),
      testField({ name: "qty", type: "integer", min_value: 0, max_value: 100 }),
    ],
  });
  const read = (search: string) => parseListQuery(new URLSearchParams(search), filtered, CAP);

  it("shows relation filters only with a target to pick from", () => {
    expect(shownFilters(filtered).map((f) => f.field)).toEqual([
      "team_id",
      "due",
      "created_at",
      "stamped",
      "price",
      "qty",
    ]);
    expect(read("filter[owner_id]=3").filters).toEqual({});
  });

  it("reads relation keys of the target's type, and null when nullable", () => {
    expect(read("filter[team_id]=7").filters).toEqual({ team_id: "7" });
    expect(read("filter[team_id]=null").filters).toEqual({ team_id: "null" });
    expect(read("filter[team_id]=abc").filters).toEqual({});
    expect(read("filter[team_id][gte]=1").filters).toEqual({});
  });

  it("reads range bounds and drops invalid ones", () => {
    const query = read(
      "filter[due][gte]=2026-01-01&filter[due][lte]=2026-01-31" +
        "&filter[created_at][gte]=2026-01-06T09:00%2B05:00" +
        "&filter[price][lte]=12.50&filter[qty][gte]=1.5&filter[stamped][gte]=2026-01-06T09:00Z",
    );
    expect(query.ranges).toEqual({
      due: { gte: "2026-01-01", lte: "2026-01-31" },
      created_at: { gte: "2026-01-06T09:00+05:00" },
      price: { lte: "12.50" },
    });
    expect(query.filters).toEqual({});
  });

  it("drops a raw `+` (decoded as a space) and a bound without its kind", () => {
    expect(read("filter[created_at][gte]=2026-01-06T09:00+05:00").ranges).toEqual({});
    expect(read("filter[due]=2026-01-01&filter[due][from]=2026-01-01").ranges).toEqual({});
  });

  it("drops a range whose from is after its to", () => {
    expect(read("filter[price][gte]=10&filter[price][lte]=2").ranges).toEqual({});
    expect(
      read(
        "filter[created_at][gte]=2026-01-06T10:00%2B05:00&filter[created_at][lte]=2026-01-06T04:30Z",
      ).ranges,
    ).toEqual({});
  });

  it("round-trips through the URL, encoding the offset's `+`", () => {
    const query = read(
      "q=ann&filter[team_id]=7&filter[created_at][gte]=2026-01-06T09:00%2B05:00" +
        "&filter[created_at][lte]=2026-01-06T18:00:59.999999%2B05:00&filter[price][gte]=-1",
    );
    const search = toSearchParams(query);
    expect(search.toString()).toBe(
      "q=ann&filter%5Bteam_id%5D=7" +
        "&filter%5Bcreated_at%5D%5Bgte%5D=2026-01-06T09%3A00%2B05%3A00" +
        "&filter%5Bcreated_at%5D%5Blte%5D=2026-01-06T18%3A00%3A59.999999%2B05%3A00" +
        "&filter%5Bprice%5D%5Bgte%5D=-1",
    );
    expect(parseListQuery(new URLSearchParams(search.toString()), filtered, CAP)).toEqual(query);
  });

  it("builds API parameters with one key per bound", () => {
    expect(
      toApiParams(read("filter[team_id]=null&filter[due][lte]=2026-01-31&filter[qty][gte]=0")),
    ).toEqual({
      page: 1,
      "filter[team_id]": "null",
      "filter[due][lte]": "2026-01-31",
      "filter[qty][gte]": "0",
    });
  });

  it("counts applied filters", () => {
    expect(activeFilterCount(read(""))).toBe(0);
    expect(activeFilterCount(read("filter[team_id]=7&filter[due][gte]=2026-01-01"))).toBe(2);
  });
});
