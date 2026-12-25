# Accessibility

FastStudio's admin aims for WCAG 2.2 level AA. This page records the audit
of the 1.x interface: how it was checked, what passes, the two problems
fixed, and what is left for a later release.

Until the items under [Left for a later release](#left-for-a-later-release)
are fixed, the admin does not fully meet WCAG 2.2 AA.

Audited on **2026-12-25** at FastStudio 1.1.0.dev0 (the interface of 1.0.1),
in Chromium, in light and dark mode.

## How it is checked

- **axe-core** (`@axe-core/playwright` 4.14) with the WCAG 2.0, 2.1 and
  2.2 A and AA rules, in both color schemes, on:
  - the sign-in page, its error, the dashboard, lists, forms with errors,
    records with related rows and file fields, and a missing page
    (`examples/basic`);
  - `contrib.auth` users, groups and permissions, the audit log, the
    password page, the open permissions combobox, the set-password dialog
    and an action's confirmation (`examples/rbac`).

  The same checks ran by hand against the three-locale server (Russian and
  Uzbek pages, `lang` set) and the custom-theme server, with no violations.
- **Keyboard only**: every page was walked with Tab and Shift+Tab, and the
  dialogs, the combobox and the action bar were operated without a mouse.
- **Visible focus**: every link, button and field must change its outline,
  shadow or border when it has keyboard focus.
- **Reflow**: pages at 320 CSS pixels wide (WCAG 1.4.10, the equivalent of
  400 % zoom on a 1280 pixel screen).
- **Contrast**: the color tokens of both themes, measured by axe where it
  can and computed by hand where it cannot (chart text inside SVG).

The checks that can be automated run in the E2E suite on every pull request
(`frontend/e2e/a11y.spec.ts`, `pnpm -C frontend test:e2e`).

## What passes

- **Structure**: landmarks (`header`, labelled `nav`s, `main`, `aside`,
  `footer`); one `h1` per page; `<html lang>` follows the locale.
- **Names and labels**: every field has a label; icon-only buttons (theme,
  dismiss, clear) have names; the language switcher is labelled; table
  headers that sort expose `aria-sort`.
- **Keyboard**:
  - the tab order follows the layout on every page, with no traps;
  - every control shows a focus indicator;
  - the confirmation and set-password dialogs are native modal `<dialog>`s:
    focus starts inside, Tab stays in the dialog and the browser's own
    controls, Escape closes it, and focus returns to the button that opened
    it;
  - the relation and many-to-many pickers follow the ARIA combobox pattern:
    `aria-expanded`, `aria-controls`, `aria-activedescendant` with the arrow
    keys, Enter to choose, Escape to close.
- **Errors**: a form that fails validation moves focus to the first invalid
  field; each field's error is linked with `aria-describedby` and
  `aria-invalid`; summary errors use `role="alert"`.
- **Status messages**: toasts are announced through a labelled live region
  (errors at once, others politely) and pause while hovered or focused.
- **Charts**: each chart has a "Show as table" alternative; chart text, axis
  labels and bars meet contrast in both themes (the "Other" bar excepted,
  below). Grid lines are decorative.
- **Contrast** (both themes): body text 16:1 or more, secondary text 5.3:1
  or more, primary and destructive buttons 4.6:1 or more, focus ring 4.9:1
  or more against the page.

## Fixed in this audit

| Problem | WCAG | Fix |
|---|---|---|
| At 320 pixels the whole page scrolled sideways on lists: visually hidden text in table cells escaped the table's scroll box. | 1.4.10 Reflow (AA) | The table's scroll box contains its cells' hidden text. |
| The sign-in error ("Invalid username or password.") and the re-authentication error had a contrast of 4.09:1 in light mode. | 1.4.3 Contrast (AA) | They use the bordered error style of the rest of the admin (4.6:1). |

## Left for a later release

None of these blocks a task. Each has an issue, and all are planned for
1.1 ([v1.1 plan](plans/v1.1.md)).

| Finding | WCAG | Suggestion | Issue |
|---|---|---|---|
| Field borders have a contrast of about 1.3:1 against the page. A field is also identified by its label and position, but its boundary is faint. | 1.4.11 Non-text contrast (AA) | A darker input border token in both themes. | [#154](https://github.com/bekzod818/faststudio/issues/154) |
| The browser tab title is the same on every page. | 2.4.2 Page titled (A) | Set the title from the page heading on each route. | [#155](https://github.com/bekzod818/faststudio/issues/155) |
| Moving to another page in the admin is not announced, and focus stays where it was. | best practice | Move focus to the new page's heading, or announce it. | [#156](https://github.com/bekzod818/faststudio/issues/156) |
| There is no "Skip to content" link; landmarks satisfy 2.4.1, but keyboard users tab through the navigation on every page. | 2.4.1 Bypass blocks (A), best practice | A skip link as the first focusable element. | [#157](https://github.com/bekzod818/faststudio/issues/157) |
| "Save changes" is disabled until the form changes, so keyboard and screen reader users cannot find it first. | best practice | Keep it enabled and report "No changes" on submit. | [#158](https://github.com/bekzod818/faststudio/issues/158) |
| The dashboard's "Show as table" buttons all have the same name. | best practice | Include the chart's title in each button's name. | [#159](https://github.com/bekzod818/faststudio/issues/159) |
| A bar chart's "Other" bar (the rows beyond its limit) has a contrast of 2.1:1 in light mode and 2.6:1 in dark mode against the card; its values are also in the chart's table. | 1.4.11 Non-text contrast (AA) | A solid muted color of at least 3:1. | [#160](https://github.com/bekzod818/faststudio/issues/160) |
| The set-password dialog focuses its Cancel button rather than the first password field. | best practice | Focus the first field in dialogs that hold a form. | [#161](https://github.com/bekzod818/faststudio/issues/161) |

Report accessibility problems as a
[GitHub issue](https://github.com/bekzod818/faststudio/issues/new/choose).
