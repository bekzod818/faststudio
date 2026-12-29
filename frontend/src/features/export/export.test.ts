import { exportUrl, toExportParams } from "./export";

const query = {
  page: 3,
  q: "red shoe",
  ordering: ["-price", "id"],
  filters: { in_stock: "true" },
  ranges: {},
};

describe("toExportParams", () => {
  it("keeps the list's search, ordering and filters and drops the page", () => {
    expect(toExportParams(query, "xlsx")).toEqual({
      format: "xlsx",
      q: "red shoe",
      ordering: "-price,id",
      "filter[in_stock]": "true",
    });
  });

  it("sends only the format for an unfiltered first page", () => {
    expect(
      toExportParams({ page: 1, q: "", ordering: [], filters: {}, ranges: {} }, "csv"),
    ).toEqual({
      format: "csv",
    });
  });
});

describe("exportUrl", () => {
  it("encodes the identity and the parameters", () => {
    expect(exportUrl("/admin/api/v1", "shop/item", query, "csv")).toBe(
      "/admin/api/v1/models/shop%2Fitem/export?format=csv&q=red+shoe&ordering=-price%2Cid&filter%5Bin_stock%5D=true",
    );
  });
});
