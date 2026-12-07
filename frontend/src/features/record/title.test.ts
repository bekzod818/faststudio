import type { Row } from "@/api/contract.gen";
import { testField, testModel } from "@/test/fixtures";

import { recordTitle } from "./title";

function row(data: Row["data"], labels: Row["labels"] = {}): Row {
  return { pk: "", data, labels, many_labels: {}, truncated: [] };
}

describe("recordTitle", () => {
  it("keeps the single-key title", () => {
    expect(recordTitle(testModel(), "7", row({ id: 7 }))).toBe(`${testModel().name} 7`);
  });

  it("names every part of a composite key with its column label", () => {
    const model = {
      ...testModel(),
      name: "Stock level",
      pk_field: "product_id",
      pk_fields: ["product_id", "warehouse"],
      fields: [
        testField({ name: "product_id", label: "Product", type: "foreign_key" }),
        testField({ name: "warehouse", label: "Warehouse" }),
      ],
    };
    const loaded = row({ product_id: 3, warehouse: "A/1,%" }, { product_id: "Widget 03" });
    expect(recordTitle(model, "3,A%2F1%2C%25", loaded)).toBe(
      "Stock level (Product: Widget 03, Warehouse: A/1,%)",
    );
    // An empty part, and a key column missing from the fields (its name stands in).
    const bare = { ...model, fields: model.fields.slice(0, 1) };
    expect(recordTitle(bare, "3,", row({ product_id: 3, warehouse: "" }))).toBe(
      "Stock level (Product: 3, warehouse: )",
    );
    // Before the record loads, the opaque key stands in.
    expect(recordTitle(model, "3,A%2F1%2C%25")).toBe("Stock level 3,A%2F1%2C%25");
  });
});
