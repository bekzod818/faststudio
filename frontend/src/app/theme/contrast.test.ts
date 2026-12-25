// Non-text contrast of the color tokens (WCAG 1.4.11, docs/accessibility.md):
// field borders (#154) and a bar chart's "Other" bar (#160) need at least
// 3:1 against the page and the card, in both themes. The ratios are computed
// from index.css itself, so a token change cannot slip below the line.
// Read from disk: Vitest replaces CSS modules, `?raw` included, with "".
// The module name is a variable because the app's tsconfig has no Node types.
const FS_MODULE = "node:fs";
const fs = (await import(/* @vite-ignore */ FS_MODULE)) as {
  readFileSync: (path: string, encoding: "utf8") => string;
};
// Vitest gives modules Node's `import.meta.dirname` (src/app/theme).
const { dirname } = import.meta as ImportMeta & { dirname: string };
const CSS_PATH = `${dirname}/../../index.css`;
const CSS = fs.readFileSync(CSS_PATH, "utf8");

/** The custom properties declared in the first `selector { ... }` block. */
function tokens(selector: string): Map<string, string> {
  const start = CSS.indexOf(`${selector} {`);
  if (start < 0) throw new Error(`no ${selector} block in index.css`);
  const body = CSS.slice(start, CSS.indexOf("}", start));
  return new Map(
    [...body.matchAll(/(--fs-[a-z-]+):\s*([^;]+);/gu)].map(([, name = "", value = ""]) => [
      name,
      value.trim(),
    ]),
  );
}

const LIGHT = tokens(":root");
// `.dark` overrides `:root`; what it leaves out stays as in light mode.
const DARK = new Map([...LIGHT, ...tokens(".dark")]);

/** 8-bit sRGB channels in 0..1, as a browser paints them. */
type Rgb = [number, number, number];

function encode(linear: number): number {
  const clamped = Math.min(1, Math.max(0, linear)); // out-of-gamut colors are clipped
  const encoded = clamped <= 0.0031308 ? 12.92 * clamped : 1.055 * clamped ** (1 / 2.4) - 0.055;
  return Math.round(encoded * 255) / 255;
}

/** CSS Color 4: oklch() through OKLab and linear sRGB to sRGB. */
function fromOklch(l: number, c: number, hue: number): Rgb {
  const a = c * Math.cos((hue * Math.PI) / 180);
  const b = c * Math.sin((hue * Math.PI) / 180);
  const l1 = (l + 0.3963377774 * a + 0.2158037573 * b) ** 3;
  const m1 = (l - 0.1055613458 * a - 0.0638541728 * b) ** 3;
  const s1 = (l - 0.0894841775 * a - 1.291485548 * b) ** 3;
  return [
    encode(4.0767416621 * l1 - 3.3077115913 * m1 + 0.2309699292 * s1),
    encode(-1.2684380046 * l1 + 2.6097574011 * m1 - 0.3413193965 * s1),
    encode(-0.0041960863 * l1 - 0.7034186147 * m1 + 1.707614701 * s1),
  ];
}

function fromHex(hex: string): Rgb {
  const digits =
    hex.length === 4
      ? hex
          .slice(1)
          .match(/./gu)
          ?.map((d) => d + d)
      : hex.slice(1).match(/../gu);
  const [r = 0, g = 0, b = 0] = (digits ?? []).map((pair) => parseInt(pair, 16) / 255);
  return [r, g, b];
}

/** The formats index.css uses: `oklch(L C H)` (L as a number or a percentage) and `#hex`. */
function parse(value: string): Rgb {
  const oklch = /^oklch\(\s*([\d.]+)(%?)\s+([\d.]+)\s+([\d.]+)\s*\)$/u.exec(value);
  if (oklch !== null) {
    const [, l = "", percent, c = "", h = ""] = oklch;
    return fromOklch(Number(l) / (percent === "%" ? 100 : 1), Number(c), Number(h));
  }
  if (/^#(?:[\da-f]{3}){1,2}$/iu.test(value)) return fromHex(value);
  throw new Error(`unsupported color format: ${value}`);
}

/** WCAG 2.x relative luminance. */
function luminance([r, g, b]: Rgb): number {
  const linear = (v: number) => (v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4);
  return 0.2126 * linear(r) + 0.7152 * linear(g) + 0.0722 * linear(b);
}

function contrast(first: string, second: string): number {
  const [high, low] = [luminance(parse(first)), luminance(parse(second))].sort((x, y) => y - x);
  return ((high ?? 0) + 0.05) / ((low ?? 0) + 0.05);
}

function token(theme: Map<string, string>, name: string): string {
  const value = theme.get(name);
  if (value === undefined) throw new Error(`${name} is not defined`);
  return value;
}

describe("the contrast computation", () => {
  it("matches known WCAG ratios", () => {
    expect(contrast("#000000", "#ffffff")).toBeCloseTo(21, 5);
    expect(contrast("#fff", "#fff")).toBe(1);
    expect(contrast("#777777", "#ffffff")).toBeCloseTo(4.48, 2);
    expect(contrast("oklch(1 0 0)", "oklch(0 0 0)")).toBeCloseTo(21, 5);
    // The light background, as theme.py pins it (#fcfcfc).
    expect(parse("oklch(0.99 0 0)")).toEqual(fromHex("#fcfcfc"));
  });

  it("rejects formats it does not know, so no token is skipped", () => {
    expect(() => parse("hsl(0 0% 50%)")).toThrow(/unsupported/u);
  });
});

describe.each([
  ["light", LIGHT],
  ["dark", DARK],
] as const)("%s theme", (_name, theme) => {
  it.each([
    ["--fs-input", "--fs-background"],
    ["--fs-input", "--fs-card"],
    ["--fs-chart-other", "--fs-background"],
    ["--fs-chart-other", "--fs-card"],
  ])("%s has at least 3:1 against %s", (foreground, background) => {
    const ratio = contrast(token(theme, foreground), token(theme, background));
    expect(ratio).toBeGreaterThanOrEqual(3);
  });
});
