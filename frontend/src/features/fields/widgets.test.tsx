import { fireEvent, render, screen } from "@testing-library/react";

import type { FieldMeta, Row } from "@/api/contract.gen";
import { FieldInput } from "@/features/form/FieldInput";
import { fromFormValue, toFormValue } from "@/features/form/codec";
import { CellValue } from "@/features/list/cells";
import { testField } from "@/test/fixtures";

const HOSTILE_URLS = [
  "javascript:alert(1)",
  "JaVaScRiPt:alert(1)",
  "\u0001javascript:alert(1)",
  " javascript:alert(1)",
  "java\tscript:alert(1)",
  "data:text/html,<b>x</b>",
  "vbscript:msgbox(1)",
  "&#106;avascript:alert(1)",
  "//evil.example",
  "/relative",
];

function cell(field: FieldMeta, value: unknown) {
  const row: Row = {
    pk: "1",
    data: { [field.name]: value },
    labels: {},
    many_labels: {},
    truncated: [],
  };
  return render(<CellValue field={field} row={row} />);
}

function input(field: FieldMeta, value: string | boolean, onChange = vi.fn()) {
  return render(
    <FieldInput
      id="f"
      field={field}
      identity="items"
      value={value}
      relationLabel={undefined}
      manyLabels={undefined}
      disabled={false}
      allowEmpty={field.nullable}
      invalid={false}
      describedBy={undefined}
      onChange={onChange}
      onBlur={vi.fn()}
      inputRef={vi.fn()}
    />,
  );
}

const url = testField({ name: "site", label: "Site", widget: "url" });
const email = testField({ name: "mail", label: "Mail", widget: "email" });
const color = testField({ name: "tint", label: "Tint", widget: "color" });

describe("url widget (B3)", () => {
  it("links a normalized http(s) URL in list cells and form previews", () => {
    const { unmount } = cell(url, "HTTPS://Example.com/a");
    const link = screen.getByRole("link", { name: "HTTPS://Example.com/a" });
    expect(link).toHaveAttribute("href", "https://example.com/a");
    expect(link).toHaveAttribute("rel", "noopener noreferrer");
    unmount();
    input(url, "https://example.com/a");
    expect(screen.getByRole("link", { name: "Open link" })).toHaveAttribute(
      "href",
      "https://example.com/a",
    );
    expect(document.querySelector("#f")).toHaveAttribute("type", "url");
  });

  it.each(HOSTILE_URLS)("never links %j", (value) => {
    const { container, unmount } = cell(url, value);
    expect(container.querySelector("a")).toBeNull();
    expect(container.textContent).toBe(value); // shown as it is, as text
    unmount();
    const form = input(url, value);
    expect(form.container.querySelector("a")).toBeNull();
  });
});

describe("email widget (B3)", () => {
  it("links a strict address", () => {
    cell(email, "ann@example.com");
    expect(screen.getByRole("link")).toHaveAttribute("href", "mailto:ann@example.com");
  });

  it.each(["ann@example.com%0D%0ABcc:x@y.z", "ann@example.com?cc=x", "a@b@c", "javascript:x@y"])(
    "never links %j",
    (value) => {
      const { container, unmount } = cell(email, value);
      expect(container.querySelector("a")).toBeNull();
      unmount();
      expect(input(email, value).container.querySelector("a")).toBeNull();
    },
  );
});

describe("color widget (B3)", () => {
  it("shows a swatch only for #rrggbb", () => {
    const { unmount } = cell(color, "#12ab9F");
    expect(screen.getByTestId("color-swatch")).toHaveStyle({ backgroundColor: "#12ab9f" });
    unmount();
    const bad = cell(color, "red; background: url(x)");
    expect(bad.container.querySelector("[style]")).toBeNull();
    expect(bad.container).toHaveTextContent("red; background: url(x)");
  });

  it("offers a picker and a text input", () => {
    const onChange = vi.fn();
    input(color, "not a colour", onChange);
    const picker = screen.getByLabelText("Tint colour");
    expect(picker).toHaveValue("#000000"); // never the unsafe value
    fireEvent.input(picker, { target: { value: "#ff0000" } });
    expect(onChange).toHaveBeenCalledWith("#ff0000");
  });
});

describe("other widgets", () => {
  it("renders radio groups for enums and booleans", () => {
    const onChange = vi.fn();
    const field = testField({
      name: "mood",
      type: "enum",
      widget: "radio",
      nullable: true,
      choices: [
        { value: "happy", label: "Happy" },
        { value: "sad", label: "Sad" },
      ],
    });
    const { unmount } = input(field, "happy", onChange);
    expect(screen.getByRole("radio", { name: "Happy" })).toBeChecked();
    fireEvent.click(screen.getByRole("radio", { name: "Sad" }));
    expect(onChange).toHaveBeenCalledWith("sad");
    expect(screen.getByRole("radio", { name: "—" })).toBeInTheDocument();
    unmount();
    const flag = testField({ name: "ok", type: "boolean", widget: "radio" });
    const toggled = vi.fn();
    input(flag, true, toggled);
    fireEvent.click(screen.getByRole("radio", { name: "No" }));
    expect(toggled).toHaveBeenCalledWith(false);
  });

  it("renders textarea, tel and code widgets, and ignores unknown or misfit widgets", () => {
    const cases: [FieldMeta, string][] = [
      [testField({ name: "a", widget: "textarea" }), "TEXTAREA"],
      [testField({ name: "b", widget: "tel" }), "INPUT"],
      [testField({ name: "c", type: "json", widget: "code" }), "TEXTAREA"],
      [testField({ name: "d", widget: "slider" }), "INPUT"],
      [testField({ name: "e", type: "integer", widget: "url" }), "INPUT"],
    ];
    for (const [field, tag] of cases) {
      const { container, unmount } = input(field, "x");
      expect(container.querySelector("#f")?.tagName).toBe(tag);
      unmount();
    }
  });
});

describe("time fields", () => {
  const time = testField({ name: "opens", type: "time", nullable: true });

  it("uses a time input and validates HH:MM[:SS[.ffffff]]", () => {
    input(time, "09:30");
    expect(document.querySelector("#f")).toHaveAttribute("type", "time");
    expect(fromFormValue(time, "09:30", "create")).toEqual({ kind: "value", value: "09:30" });
    expect(fromFormValue(time, "23:59:59.123456", "create")).toEqual({
      kind: "value",
      value: "23:59:59.123456",
    });
    for (const bad of ["24:00", "9:30", "09:60", "09:30+02:00", "noon"]) {
      expect(fromFormValue(time, bad, "create").kind).toBe("error");
    }
  });

  it("shows stored values with at most milliseconds", () => {
    expect(toFormValue(time, "09:30:05.000120")).toBe("09:30:05.000");
    expect(toFormValue(time, null)).toBe("");
  });

  it("is text in list cells", () => {
    cell(time, "09:30:00");
    expect(screen.getByText("09:30:00")).toBeInTheDocument();
  });
});
