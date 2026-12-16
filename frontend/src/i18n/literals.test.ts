// The literal text scan (ADR-0025 §8): visible English must come from the
// catalogs, never from source literals. It parses every module with the
// TypeScript compiler (already a dev dependency) and fails on:
// - JSX text with a letter;
// - letter-bearing literals given to text attributes and props
//   (`aria-label`, `title`, `placeholder`, `alt`, `label`, ...), or shown
//   as JSX children (`{busy ? "Saving…" : "Save"}`);
// - literals passed to `new ApiError(...)`, `toast.*(...)` and
//   `document.title =`;
// - anywhere else (`.ts` and `.tsx`, through `?:`, `&&`, `||`, `??` and
//   `+`): literals with a letter and a space, and capitalised single words
//   that a function returns or an expression picks (`return "Other"`,
//   `label ?? "Count"`).
// Not text: imports, object keys, types, `new Error(...)` (developer
// diagnostics, never shown in the UI), non-text JSX attributes such as
// `className` (up to the nearest function), and Tailwind class lists in
// `cn()`/`cva()`/`clsx()` arguments or in constants named in capitals.
import ts from "typescript";

const SOURCES = import.meta.glob<string>(
  [
    "/src/**/*.{ts,tsx}",
    "!/src/**/*.test.{ts,tsx}",
    "!/src/test/**",
    "!/src/i18n/{en,uz,ru}.ts", // the catalogs themselves
    "!/src/api/contract.gen.ts",
  ],
  { query: "?raw", import: "default", eager: true },
);

/** Text that is not English prose: code shown as code, proper nouns. */
const ALLOWED = new Set([
  "admin.register(...)",
  "FastStudio",
  "FastStudio (dev)",
  "(prefers-color-scheme: dark)", // a media query
]);

/** Tailwind class lists (`"flex items-center gap-2"`): lower-case tokens, one with a hyphen. */
const CLASS_TOKEN = /^!?[a-z][a-z0-9-]*(?:[:/][a-z0-9.[\]%-]+)*$/u;
function isClassList(text: string): boolean {
  const tokens = text.trim().split(/\s+/u);
  return tokens.every((token) => CLASS_TOKEN.test(token)) && tokens.some((t) => t.includes("-"));
}

/** A capitalised single word ("Other", "Yes."): reported where a value is chosen or returned. */
const WORD = /^\p{Lu}\p{Ll}+[.…?!]?$/u;

/** Attributes and props that carry text a person reads. */
const TEXT_PROPS = new Set([
  "aria-label",
  "aria-valuetext",
  "title",
  "placeholder",
  "alt",
  "label",
  "ariaLabel",
  "description",
  "confirmLabel",
  "cancelLabel",
  "submitLabel",
]);

const LETTER = /\p{L}/u;
const PROSE = /\p{L}.*\s|\s.*\p{L}/u;

interface Finding {
  file: string;
  line: number;
  text: string;
}

function literalText(node: ts.Node): string | null {
  if (ts.isStringLiteral(node) || ts.isNoSubstitutionTemplateLiteral(node)) return node.text;
  if (ts.isTemplateExpression(node)) {
    return [node.head.text, ...node.templateSpans.map((span) => span.literal.text)].join("");
  }
  return null;
}

/** The literals an expression can evaluate to: through `?:`, `&&`, `||`, `??`, `+` and parens. */
function shownLiterals(node: ts.Expression): ts.Expression[] {
  if (ts.isParenthesizedExpression(node)) return shownLiterals(node.expression);
  if (ts.isConditionalExpression(node)) {
    return [...shownLiterals(node.whenTrue), ...shownLiterals(node.whenFalse)];
  }
  if (ts.isBinaryExpression(node) && node.operatorToken.kind === ts.SyntaxKind.PlusToken) {
    return [...shownLiterals(node.left), ...shownLiterals(node.right)];
  }
  if (
    ts.isBinaryExpression(node) &&
    [
      ts.SyntaxKind.AmpersandAmpersandToken,
      ts.SyntaxKind.BarBarToken,
      ts.SyntaxKind.QuestionQuestionToken,
    ].includes(node.operatorToken.kind)
  ) {
    return [
      node.right,
      ...(node.operatorToken.kind === ts.SyntaxKind.AmpersandAmpersandToken
        ? []
        : shownLiterals(node.left)),
      ...shownLiterals(node.right),
    ].filter((part, index, all) => all.indexOf(part) === index && literalText(part) !== null);
  }
  return literalText(node) === null ? [] : [node];
}

function isToastCall(node: ts.CallExpression): boolean {
  const callee = node.expression;
  return (
    (ts.isIdentifier(callee) && callee.text === "toast") ||
    (ts.isPropertyAccessExpression(callee) &&
      ts.isIdentifier(callee.expression) &&
      callee.expression.text === "toast")
  );
}

/** The non-text JSX attribute `node` sits in (`className={cn(...)}`), if any. */
function ancestorAttribute(node: ts.Node, sourceFile: ts.SourceFile): ts.JsxAttribute | null {
  for (let current = node.parent as ts.Node | undefined; current; current = current.parent) {
    if (ts.isJsxAttribute(current)) {
      return TEXT_PROPS.has(current.name.getText(sourceFile)) ? null : current;
    }
    if (ts.isJsxElement(current) || ts.isJsxSelfClosingElement(current)) return null;
    if (ts.isFunctionLike(current)) return null; // a handler's own text is still text
  }
  return null;
}

/** Inside `cn()`/`cva()`/`clsx()` or a constant named in capitals (`VARIANT_CLASSES`)? */
function inClassContext(node: ts.Node): boolean {
  for (let current = node.parent as ts.Node | undefined; current; current = current.parent) {
    if (ts.isCallExpression(current) && /^(?:cn|cva|clsx)$/u.test(current.expression.getText())) {
      return true;
    }
    if (ts.isVariableDeclaration(current)) return /^[A-Z][A-Z0-9_]*$/u.test(current.name.getText());
    if (ts.isFunctionLike(current)) return false;
  }
  return false;
}

function isNamed(node: ts.Expression, name: string): boolean {
  return ts.isIdentifier(node) && node.text === name;
}

function isDocumentTitle(node: ts.Node): boolean {
  return (
    ts.isPropertyAccessExpression(node) &&
    node.name.text === "title" &&
    isNamed(node.expression, "document")
  );
}

export function scan(file: string, source: string): Finding[] {
  const tsx = file.endsWith(".tsx");
  const sourceFile = ts.createSourceFile(
    file,
    source,
    ts.ScriptTarget.Latest,
    true,
    tsx ? ts.ScriptKind.TSX : ts.ScriptKind.TS,
  );
  const findings: Finding[] = [];
  const reported = new Set<ts.Node>();
  const report = (node: ts.Node, text: string) => {
    const trimmed = text.trim().replace(/\s+/gu, " ");
    if (reported.has(node) || !LETTER.test(trimmed) || ALLOWED.has(trimmed)) return;
    reported.add(node);
    const { line } = sourceFile.getLineAndCharacterOfPosition(node.getStart(sourceFile));
    findings.push({ file, line: line + 1, text: trimmed });
  };
  const reportLiterals = (expression: ts.Expression) => {
    for (const literal of shownLiterals(expression)) report(literal, literalText(literal) ?? "");
  };

  const visit = (node: ts.Node): void => {
    if (ts.isImportDeclaration(node) || ts.isExportDeclaration(node)) return;
    if (ts.isLiteralTypeNode(node) || ts.isTypeNode(node)) return;
    // Developer diagnostics: thrown before (or outside) any rendered page.
    if (ts.isNewExpression(node) && isNamed(node.expression, "Error")) return;

    if (ts.isJsxText(node)) report(node, node.text);
    if (ts.isJsxAttribute(node) && TEXT_PROPS.has(node.name.getText(sourceFile))) {
      const value = node.initializer;
      if (value !== undefined && ts.isStringLiteral(value)) report(value, value.text);
      if (value !== undefined && ts.isJsxExpression(value) && value.expression !== undefined) {
        reportLiterals(value.expression);
      }
    }
    if (
      ts.isJsxExpression(node) &&
      node.expression !== undefined &&
      (ts.isJsxElement(node.parent) || ts.isJsxFragment(node.parent))
    ) {
      reportLiterals(node.expression);
    }
    // `{ value: "true", label: "Yes" }`: options and props built as objects.
    if (
      ts.isPropertyAssignment(node) &&
      (ts.isIdentifier(node.name) || ts.isStringLiteral(node.name)) &&
      TEXT_PROPS.has(node.name.text)
    ) {
      reportLiterals(node.initializer);
    }
    if (ts.isNewExpression(node) && isNamed(node.expression, "ApiError")) {
      for (const argument of node.arguments ?? []) {
        if (ts.isStringLiteral(argument) && PROSE.test(argument.text))
          report(argument, argument.text);
        else if (!ts.isStringLiteral(argument)) reportLiterals(argument);
      }
    }
    if (ts.isCallExpression(node) && isToastCall(node)) {
      for (const argument of node.arguments) reportLiterals(argument);
    }
    if (
      ts.isBinaryExpression(node) &&
      node.operatorToken.kind === ts.SyntaxKind.EqualsToken &&
      isDocumentTitle(node.left)
    ) {
      reportLiterals(node.right);
    }
    // Anywhere else: prose (a letter and a space), and capitalised words that
    // a function returns or an expression picks. Class lists, object keys and
    // non-text JSX attributes (`className`, `href`, ...) are not text.
    const text = literalText(node);
    const parent = node.parent as ts.Node | undefined; // undefined on the file itself
    if (text !== null && parent !== undefined) {
      const isKey =
        (ts.isPropertyAssignment(parent) && parent.name === node) ||
        ts.isComputedPropertyName(parent);
      const inOtherAttribute = ancestorAttribute(node, sourceFile) !== null;
      const picked =
        ts.isReturnStatement(parent) ||
        (ts.isConditionalExpression(parent) && parent.condition !== node) ||
        (ts.isBinaryExpression(parent) &&
          parent.right === node &&
          [ts.SyntaxKind.BarBarToken, ts.SyntaxKind.QuestionQuestionToken].includes(
            parent.operatorToken.kind,
          ));
      if (!isKey && !inOtherAttribute && !(inClassContext(node) && isClassList(text))) {
        if (PROSE.test(text) || (picked && WORD.test(text))) report(node, text);
      }
    }
    ts.forEachChild(node, visit);
  };
  visit(sourceFile);
  return findings;
}

describe("the literal text scan", () => {
  it("finds no hard-coded English in the SPA", () => {
    const findings = Object.entries(SOURCES).flatMap(([file, source]) => scan(file, source));
    expect(findings.map(({ file, line, text }) => `${file}:${String(line)}: ${text}`)).toEqual([]);
  });

  it("scans every module", () => {
    expect(Object.keys(SOURCES).length).toBeGreaterThan(50);
    expect(Object.keys(SOURCES)).toContain("/src/features/list/ListPage.tsx");
    expect(Object.keys(SOURCES)).toContain("/src/api/client.ts");
  });

  // The scan is only as good as what it catches: each of these must be found.
  it.each([
    ["a.tsx", "const a = <p>Hello there</p>;"],
    ["a.tsx", "const a = <p>{busy ? 'Saving…' : label}</p>;"],
    ["a.tsx", "const a = <p>{error ?? 'Failed'}</p>;"],
    ["a.tsx", "const a = <p>{count > 0 && `Only ${count} left`}</p>;"],
    ["a.tsx", 'const a = <input aria-label="Search" />;'],
    ["a.tsx", "const a = <img alt={`Photo of ${name}`} />;"],
    ["a.tsx", 'const a = <Dialog title={open ? "Leave?" : ""} cancelLabel="Stay" />;'],
    ["a.tsx", 'const a = <input placeholder={"Type…"} />;'],
    ["a.tsx", 'toast.error("Saving failed.");'],
    ["a.tsx", "toast.success(`${title} deleted.`);"],
    ["a.ts", 'throw new ApiError(0, "network_error", "The server could not be reached.");'],
    ["a.ts", "document.title = 'Admin';"],
    ["a.tsx", 'setError("Enter your username and password.");'],
    ["a.tsx", 'const schema = z.string().min(1, "Enter your username.");'],
    ["a.tsx", 'const status = busy ? "Loading more…" : "";'],
    ["a.tsx", 'setErrors({ form: "Too many attempts." });'],
    ["a.tsx", 'const text = <p>{String(count) + " records"}</p>;'],
    ["a.tsx", 'function label(v: string) { if (v === "null") return "Empty"; return v; }'],
    ["a.ts", 'const label = point.other ? "Other" : point.label;'],
    ["a.ts", 'const name = widget.value_label ?? "Count";'],
    ["a.tsx", 'const a = <b className="x" onClick={() => setError("Saving failed.")} />;'],
    ["a.ts", 'const message = "sign-in failed";'],
    ["a.tsx", 'const options = [{ value: "true", label: "Yes" }];'],
    ["a.ts", 'const props = { title: "Delete?", "aria-label": `Remove ${name}` };'],
    ["a.ts", 'const message = "Enter a number.";'],
    ["a.ts", "const message = `Use at most ${n} characters.`;"],
  ])("catches %s: %s", (file, source) => {
    expect(scan(file, source)).not.toEqual([]);
  });

  it.each([
    ["a.tsx", 'const a = <p className="flex items-center gap-2">{t("common.loading")}</p>;'],
    ["a.tsx", 'const a = <a href="/x" aria-label={t("common.download", { name })}><Icon /></a>;'],
    ["a.tsx", "const a = <code>admin.register(...)</code>;"],
    ["a.ts", 'import { x } from "some module";'],
    ["a.ts", 'const style = { "font family": 1 };'],
    ["a.ts", 'throw new Error("FastStudio: the runtime config block is invalid.");'],
    ["a.ts", 'type Mode = "create new";'],
    ["a.tsx", 'const a = <p className={cn("flex items-center gap-2", big && "text-lg")} />;'],
    ["a.ts", 'const VALUE = "text-3xl font-semibold tabular-nums";'],
    ["a.ts", 'if (event.key === "Home") move(0);'],
    ["a.ts", 'const kind = key === "Home" ? 0 : 1;'],
    ["a.ts", 'new ApiError(0, "session_ending", t("api.sessionEnding"));'],
    ["a.ts", 'new DOMException(t("api.uploadCancelled"), "AbortError");'],
  ])("lets %s through: %s", (file, source) => {
    expect(scan(file, source)).toEqual([]);
  });
});
