# ADR-0003: Schema-driven generic UI

- Status: Accepted
- Date: 2026-11-23
- Amended by: ADR-0029 §1.2 (2026-12-24): from 1.0 a breaking change to the
  HTTP API needs a new path, `/api/v2`, with `schema_version "2"`, and
  only in a major release.

## Context

Django-style admins generate UI per model. With a prebuilt SPA we cannot
generate frontend code per user model.

## Decision

The backend publishes a versioned metadata document (`GET /api/v1/meta`,
`schema_version: "1"`) describing every registered model and field. The SPA is
generic: list columns, filters, form widgets and validation (Zod schemas) are
derived from that metadata at runtime. The server remains the source of truth
and re-validates every input.

## Consequences

- No per-model frontend code; adding a model is purely Python.
- New field types need coordinated backend + frontend work (see the
  `add-field-type` skill); custom widgets require a future registry (ROADMAP).
- Additive metadata changes keep `schema_version`; breaking ones bump it.

## Amendment (2026-12-02, ADR-0019)

Client-side validation is a hand-written codec
(`frontend/src/features/form/codec.ts`) driven by the same metadata, not
generated Zod schemas; zod is used only by the login form. The server stays
authoritative. Custom widgets are served as hints from a closed built-in set
(`FieldMeta.widget`, ADR-0019); host JavaScript is not loaded.
