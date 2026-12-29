# Accessibility

FastStudio's admin targets WCAG 2.2 level AA. This page records the audit
of the 1.x interface (how it was checked, what passes, what was fixed) and
the [conformance statement](#conformance-statement).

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
    and an action's confirmation (`examples/rbac`);
  - in Uzbek and Russian, the sign-in page, the dashboard, a list and an
    edit form, with `lang` checked (the three-locale test server).
  - the sign-in page with a host notice, and a list and a record with a
    protected account and its badge (the protected-accounts test server,
    ADR-0031).

  The same checks ran by hand against the custom-theme server, with no
  violations.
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
    keys, Enter to choose, Escape to close (the list's relation filters
    too);
  - a list's range filters are `fieldset`s named by their `legend`, with
    labelled "From" and "To" inputs; Enter applies them; a value that cannot
    be sent is announced (`role="alert"`) and linked to its inputs with
    `aria-describedby` and `aria-invalid`, and focus moves to the first
    one. Clearing a filter keeps focus with the filters.
- **Errors**: a form that fails validation moves focus to the first invalid
  field; each field's error is linked with `aria-describedby` and
  `aria-invalid`; summary errors use `role="alert"`.
- **Status messages**: toasts are announced through a labelled live region
  (errors at once, others politely) and pause while hovered or focused.
- **Charts**: each chart has a "Show as table" alternative; chart text, axis
  labels and bars meet contrast in both themes. Grid lines are decorative.
- **Contrast** (both themes): body text 16:1 or more, secondary text 5.3:1
  or more, primary and destructive buttons 4.6:1 or more, focus ring 4.9:1
  or more against the page; field borders and a bar chart's "Other" bar
  3.5:1 or more against the page and the card (see below).

## Fixed in this audit

| Problem | WCAG | Fix |
|---|---|---|
| At 320 pixels the whole page scrolled sideways on lists: visually hidden text in table cells escaped the table's scroll box. | 1.4.10 Reflow (AA) | The table's scroll box contains its cells' hidden text. |
| The sign-in error ("Invalid username or password.") and the re-authentication error had a contrast of 4.09:1 in light mode. | 1.4.3 Contrast (AA) | They use the bordered error style of the rest of the admin (4.6:1). |

## Fixed in 1.1

The findings the audit left for a later release, each with its issue
([v1.1 plan](plans/v1.1.md)):

| Finding | WCAG | Fix | Issue |
|---|---|---|---|
| Field borders had a contrast of about 1.2:1 (light) and 1.3:1 (dark) against the page. | 1.4.11 Non-text contrast (AA) | Fields (inputs, selects, text areas, comboboxes) use a darker border token, `--fs-input`: 3.86:1 against the page and 3.96:1 against the card in light mode, 3.85:1 and 3.66:1 in dark mode. `--fs-border` stays for decorative dividers. A unit test computes the ratios from `index.css`. | [#154](https://github.com/bekzod818/faststudio/issues/154) |
| The browser tab title was the same on every page. | 2.4.2 Page titled (A) | Every page is titled `<page> · <admin title>` from its heading (sign-in, dashboard, lists, records, forms, the password page, error and missing pages), in the active locale, also after a language switch. | [#155](https://github.com/bekzod818/faststudio/issues/155) |
| Moving to another page in the admin was not announced, and focus stayed where it was. | best practice | After an in-app navigation, focus moves to the new page's `h1`. Not on the first load, and not when only a list's search, filters, sorting or page change. | [#156](https://github.com/bekzod818/faststudio/issues/156) |
| There was no "Skip to content" link. | 2.4.1 Bypass blocks (A), best practice | A "Skip to main content" link (localized) is the first focusable element; it shows when focused and moves focus to `main`. | [#157](https://github.com/bekzod818/faststudio/issues/157) |
| "Save changes" was disabled until the form changed. | best practice | It is always enabled; saving an unchanged form reports "No changes to save." as a polite status and sends no request. | [#158](https://github.com/bekzod818/faststudio/issues/158) |
| The dashboard's "Show as table" buttons all had the same name. | best practice | Each button's name adds its chart's title after the visible text ("Show as table: Orders by status"), so the name still starts with what is shown (WCAG 2.5.3). | [#159](https://github.com/bekzod818/faststudio/issues/159) |
| A bar chart's "Other" bar had a contrast of 2.1:1 (light) and 2.6:1 (dark) against the card. | 1.4.11 Non-text contrast (AA) | A solid muted color, `--fs-chart-other`: 3.56:1 against the page and 3.65:1 against the card in light mode, 4.20:1 and 3.99:1 in dark mode. | [#160](https://github.com/bekzod818/faststudio/issues/160) |
| The set-password dialog focused its Cancel button rather than the first password field. | best practice | Dialogs that hold a form focus their first field; confirmations still start on Cancel. | [#161](https://github.com/bekzod818/faststudio/issues/161) |
| A disabled select looked like an enabled one. | best practice | Selects get the disabled look and cursor of other fields. | [#134](https://github.com/bekzod818/faststudio/issues/134) |

Tests keep them fixed. The Playwright suite checks a unique title on every
page (#155), focus on the heading after a navigation (#156), the skip link
(#157), saving an unchanged form without a request (#158), the set-password
dialog's first field (#161) and the disabled select's look (#134). Unit
tests check the contrast of the two tokens, computed from `index.css`
(#154, #160), and each "Show as table" button's name (#159).

## Conformance statement

- **Standard**: WCAG 2.2, level AA.
- **Date**: 2026-12-26.
- **Status**: FastStudio's admin meets WCAG 2.2 AA as far as the checks below
  can tell; no known failures remain.
- **How it was tested**:
  - axe-core (`@axe-core/playwright`) with the WCAG 2.0, 2.1 and 2.2 A and
    AA rules, run by Playwright in Chromium (the only browser the E2E suite
    runs), in light and dark mode, with zero violations of any impact:
    in English on every page listed under [How it is checked](#how-it-is-checked),
    and in Uzbek and Russian on the sign-in page, the dashboard, a list and
    a record's edit form (`tests/e2e/locales_server.py`; that server has no
    password page, so the password page is checked in English only);
  - keyboard only, as under [How it is checked](#how-it-is-checked);
  - manual screen reader testing is not part of this statement.
- **Covered**: the admin interface FastStudio ships (the single-page app
  under `base_url`), with its built-in text in English, Uzbek and Russian.
- **Not covered**:
  - content the host application supplies: model and field labels, help and
    notice text, choice labels, uploaded files, logos, and theme colors
    beyond the startup contrast check of the primary color;
  - charts beyond their "Show as table" alternative (the chart image is
    described by a text summary, and its data is in the table);
  - the `faststudio` command-line interface.

Report accessibility problems as a
[GitHub issue](https://github.com/bekzod818/faststudio/issues/new/choose).
