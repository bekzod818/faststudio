import { render, screen } from "@testing-library/react";

import { Input } from "./input";
import { NativeSelect } from "./native-select";
import { Textarea } from "./textarea";

const DISABLED = ["disabled:cursor-not-allowed", "disabled:opacity-50"];

function renderFields(disabled: boolean) {
  render(
    <>
      <Input aria-label="text" disabled={disabled} />
      <Textarea aria-label="notes" disabled={disabled} />
      <NativeSelect aria-label="status" disabled={disabled}>
        <option>Done</option>
      </NativeSelect>
    </>,
  );
  return [
    screen.getByRole("textbox", { name: "text" }),
    screen.getByRole("textbox", { name: "notes" }),
    screen.getByRole("combobox", { name: "status" }),
  ];
}

describe("form fields", () => {
  it("all look disabled the same way, the select included (#134)", () => {
    for (const field of renderFields(true)) {
      expect(field).toBeDisabled();
      expect(field).toHaveClass(...DISABLED);
    }
  });

  it("outline themselves with the input border token, not the divider one (#154)", () => {
    for (const field of renderFields(false)) {
      expect(field).toHaveClass("border-input");
      expect(field).not.toHaveClass("border-border");
    }
  });
});
