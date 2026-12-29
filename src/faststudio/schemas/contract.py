"""Pydantic models defining the FastStudio HTTP API contract (ADR-0007).

These models are the single source of truth for API shapes. They are exported
to `contract.schema.json` and generated into TypeScript for the SPA; never
edit those artifacts by hand. Additive changes keep `SCHEMA_VERSION`;
removing or changing a field is breaking and needs an ADR.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, RootModel

from faststudio.introspection._types import FieldType

__all__ = [
    "SCHEMA_VERSION",
    "ActionMeta",
    "ActionRequest",
    "ActionResponse",
    "CapabilitiesMeta",
    "ChangePasswordRequest",
    "ChartData",
    "ChartPoint",
    "ChoiceMeta",
    "ChoicesResponse",
    "ErrorBody",
    "ErrorCode",
    "ErrorResponse",
    "ExportFormat",
    "FieldMeta",
    "FieldType",
    "FilterMeta",
    "LinkCount",
    "LinkCountsResponse",
    "ListResponse",
    "LoginRequest",
    "MetaResponse",
    "MetricData",
    "ModelMeta",
    "PermissionsMeta",
    "RecordsData",
    "RelationMeta",
    "Row",
    "SetPasswordRequest",
    "SpaConfig",
    "UploadMeta",
    "UploadResponse",
    "UserMeta",
    "UserResponse",
    "ValidationIssue",
    "WidgetData",
    "WidgetMeta",
]

SCHEMA_VERSION: Literal["1"] = "1"
MAX_USERNAME_LENGTH = 150
# argon2 cost grows with input; cap passwords so a huge body cannot stall the server.
MAX_PASSWORD_LENGTH = 1024
# Integers JavaScript represents exactly. Larger values travel as strings.
MAX_SAFE_INTEGER = 2**53 - 1
# No C0/C1 control characters or line/paragraph separators (log injection,
# driver errors on NUL) and no bidi overrides.
USERNAME_PATTERN = r"^[^\x00-\x1f\x7f-\x9f\u2028\u2029\u202a-\u202e\u2066-\u2069]+$"

ErrorCode = Literal[
    "invalid_query",
    "not_authenticated",
    "invalid_credentials",
    "csrf_failed",
    "forbidden",
    "out_of_scope",
    "action_refused",
    "not_found",
    "method_not_allowed",
    "conflict",
    "self_lockout",
    "last_admin",
    "protected_account",
    "validation_error",
    "payload_too_large",
    "rate_limited",
    "export_too_large",
    "internal_error",
    "service_unavailable",
    "storage_full",
]


#: A file format of `GET /models/{identity}/export` (ADR-0022).
ExportFormat = Literal["csv", "xlsx"]


class _Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ChoiceMeta(_Contract):
    """One allowed value: wire `value` and display `label`."""

    value: str
    label: str


class RelationMeta(_Contract):
    """Many-to-one target.

    `target_identity` and `target_field` are both null when the target model is
    not registered; otherwise `target_field` is the target's primary key.
    """

    target_identity: str | None
    target_field: str | None
    value_type: FieldType


class UploadMeta(_Contract):
    """Limits of a file or image field (`ModelAdmin.uploads`, ADR-0023 §4).

    `accept` lists the accepted media types; null accepts any type (images:
    PNG, JPEG, GIF and WebP).
    """

    max_bytes: int
    accept: list[str] | None


class FieldMeta(_Contract):
    """Description of one visible field (see docs/api-contract.md, "Field flags").

    `min_value`/`max_value` are only published within ±(2**53 - 1); wider
    ranges (BigInteger) are null and enforced by the server.
    """

    name: str
    label: str
    type: FieldType
    nullable: bool
    required: bool
    readonly: bool
    create_only: bool
    primary_key: bool
    default: JsonValue
    has_default: bool
    max_length: int | None
    min_value: int | None
    max_value: int | None
    choices: list[ChoiceMeta] | None
    relation: RelationMeta | None
    timezone: bool | None
    precision: int | None
    scale: int | None
    help_text: str | None
    #: Most related keys of a `many_to_many` field (read and write); null otherwise.
    max_items: int | None
    #: `ModelAdmin.widgets` (ADR-0019): textarea, email, url, tel, color, radio or
    #: code; null is the type's default. Clients fall back to the default for
    #: values they do not know.
    widget: str | None = None
    #: Set exactly for `file` and `image` fields (ADR-0023). Their value is
    #: `{"name": str}` or null on read; on write, an upload token, or null to clear.
    upload: UploadMeta | None = None


class FilterMeta(_Contract):
    """A list filter (ADR-0032). Clients skip a `kind` they do not know.

    - `boolean`: `filter[f]=true|false` (no choices);
    - `choice`: `filter[f]=<choice value>`, one of `choices`;
    - `relation`: `filter[f]=<target key>`; the target is the field's
      `FieldMeta.relation`, its values come from the choices endpoint;
    - `date_range`, `datetime_range`, `number_range`: `filter[f][gte]=` and/or
      `filter[f][lte]=`, both inclusive.

    `null` (no value) is accepted by `boolean`, `choice` and `relation` filters
    on nullable fields. `choices` is empty for every kind but `choice`.
    """

    field: str
    kind: Literal["boolean", "choice", "relation", "date_range", "datetime_range", "number_range"]
    choices: list[ChoiceMeta]


class PermissionsMeta(_Contract):
    """Actions the signed-in admin may take on a model (ADR-0011 §5).

    `view` is always true in `/meta`, which lists only viewable models.
    """

    view: bool
    create: bool
    edit: bool
    delete: bool


class AccountMeta(_Contract):
    """The model holds the admins' accounts (ADR-0009).

    On the record of the signed-in admin (`pk == MetaResponse.user.id`), the
    `protected_fields` cannot be changed and the record cannot be deleted; the
    server refuses with `self_lockout`.
    """

    protected_fields: list[str]
    #: The superuser-like flag (e.g. ``is_admin``) only an admin holding every
    #: permission may change, when the form shows it; null otherwise.
    admin_flag: str | None
    #: `POST /models/{identity}/items/{pk}/password` is available to this admin
    #: (it needs every permission; never for their own record).
    set_password: bool


class ActionMeta(_Contract):
    """A bulk or row action the admin may run on the model (ADR-0015)."""

    name: str
    label: str
    #: Where the UI offers it; clients ignore unknown values.
    placement: Literal["bulk", "row", "both"]
    #: Question to confirm before running, or null.
    confirm: str | None
    destructive: bool


class RelatedMeta(_Contract):
    """A panel of child records on the record page (ADR-0021).

    List the children with `GET /models/{target_identity}/items` plus
    `related_to=<identity>.<name>` and `parent=<pk>`; create one with
    `fk_field` set to the parent's key.
    """

    #: The parent's relationship name.
    name: str
    #: The child model's plural name.
    label: str
    target_identity: str
    #: The child's field holding the parent's key.
    fk_field: str


class ModelMeta(_Contract):
    """Everything the SPA needs to render one registered model."""

    identity: str
    name: str
    name_plural: str
    icon: str | None
    #: The first primary-key field (the only one unless the key is composite).
    pk_field: str
    #: Every primary-key field in key order (ADR-0020); one entry for single keys.
    pk_fields: list[str]
    list_display: list[str]
    search_fields: list[str]
    list_filter: list[FilterMeta]
    #: Default sort as `field` / `-field`.
    ordering: list[str]
    sortable_fields: list[str]
    page_size: int
    permissions: PermissionsMeta
    fields: list[FieldMeta]
    #: Set on the model that stores the admins' accounts, else null.
    account: AccountMeta | None
    #: Actions the admin may run (model-level permission), in declaration order.
    actions: list[ActionMeta]
    #: Related panels (ADR-0021) whose child model the admin may view.
    related: list[RelatedMeta]
    #: Export formats this admin may use now (ADR-0022); empty when export is
    #: off for the model or not permitted.
    export_formats: list[ExportFormat]


class UserMeta(_Contract):
    """The signed-in admin."""

    id: str
    username: str


class UserResponse(_Contract):
    """`POST /auth/login` and `GET /auth/me`."""

    user: UserMeta


class CapabilitiesMeta(_Contract):
    """Optional features the signed-in admin may use (ADR-0011, ADR-0013)."""

    #: `POST /auth/password` (change one's own password).
    change_password: bool
    #: `POST /auth/sign-out-everywhere` (v0.2, M20).
    sign_out_everywhere: bool


class WidgetMeta(_Contract):
    """A dashboard widget the admin may see (ADR-0024 §5); its data: `GET /dashboard/{id}`.

    Listed only when the admin may view the model (`identity`). Kind-specific
    fields are null for the other kinds.
    """

    #: The widget's position in `Admin(dashboard=...)`, as a string.
    id: str
    kind: Literal["metric", "records", "chart"]
    title: str
    identity: str
    #: records: the columns to render (fields of the model).
    fields: list[str] | None = None
    #: chart: bars, or a line over date buckets.
    chart_kind: Literal["bar", "line"] | None = None
    #: chart: the UTC date bucket; null for category charts.
    bucket: Literal["day", "week", "month"] | None = None
    #: chart: what each point aggregates.
    aggregate: Literal["count", "sum", "avg", "min", "max"] | None = None
    #: chart: the group field's label (the category or date axis).
    group_label: str | None = None
    #: chart: the aggregated field's label, or "Count".
    value_label: str | None = None


class MetaResponse(_Contract):
    """`GET /meta`."""

    schema_version: Literal["1"]
    version: str
    title: str
    show_powered_by: bool
    user: UserMeta
    models: list[ModelMeta]
    capabilities: CapabilitiesMeta
    #: Most records one action may run on (`Admin(max_action_keys=...)`): the
    #: SPA limits its selection to this many rows.
    max_action_keys: int = Field(ge=1)
    #: Most rows one export may hold (`Admin(max_export_rows=...)`, ADR-0022).
    max_export_rows: int = Field(ge=1)
    #: Dashboard widgets the admin may see, in declaration order (ADR-0024).
    dashboard: list[WidgetMeta] = Field(default_factory=list)


class Row(_Contract):
    """One record: primary key as a string, visible field values, relation labels."""

    pk: str
    data: dict[str, JsonValue]
    labels: dict[str, str]
    #: Detail rows: labels of many-to-many keys, `{field: {key: label}}`; empty otherwise.
    many_labels: dict[str, dict[str, str]]
    #: Detail rows: many-to-many fields with more than `max_items` links (read-only there).
    truncated: list[str]
    #: Item and list rows of the account model: the account is protected
    #: (ADR-0031 §2): edits, deletion and setting its password answer
    #: `409 protected_account`. False everywhere else.
    account_protected: bool = False


class MetricData(_Contract):
    """A metric's number (ADR-0024 §5): an int, a float, a decimal string or null."""

    kind: Literal["metric"]
    value: int | float | str | None


class RecordsData(_Contract):
    """A recent-records widget's rows, in the list's `Row` shape."""

    kind: Literal["records"]
    rows: list[Row]


class ChartPoint(_Contract):
    """One point of a chart.

    `key` is the group's wire value (null for the null group, "(none)", and for
    the remainder point, which has `other` set), or the ISO bucket start
    (`YYYY-MM-DD`, or `YYYY-MM` for months). `label` is for display.
    """

    key: str | int | float | bool | None
    label: str
    value: int | float | str | None
    other: bool


class ChartData(_Contract):
    """A chart's points; `truncated` when categories beyond `limit` were dropped."""

    kind: Literal["chart"]
    points: list[ChartPoint]
    truncated: bool


class WidgetData(
    RootModel[Annotated[MetricData | RecordsData | ChartData, Field(discriminator="kind")]]
):
    """`GET /dashboard/{id}`: one widget's data, tagged by `kind` (ADR-0024 §5)."""

    model_config = ConfigDict(frozen=True)


class ListResponse(_Contract):
    """`GET /models/{identity}/items`."""

    items: list[Row]
    total: int
    page: int
    page_size: int


class ChoicesResponse(_Contract):
    """`GET /models/{identity}/fields/{field}/choices`."""

    items: list[ChoiceMeta]
    total: int


class LinkCount(_Contract):
    """Links of one many-to-many field that deleting a record would remove."""

    #: Model that declares the field (the record's own model, or one pointing at it).
    identity: str
    field: str
    label: str
    count: int


class LinkCountsResponse(_Contract):
    """`GET /models/{identity}/items/{pk}/links`: every affected opted-in field."""

    items: list[LinkCount]


class ActionRequest(_Contract):
    """`POST /models/{identity}/actions/{name}`: the selected primary keys (URL form)."""

    pks: list[str] = Field(min_length=1)


class UploadResponse(_Contract):
    """A stored upload (ADR-0023 §5): send `token` as the field's value within an hour."""

    token: str
    name: str


class ActionResponse(_Contract):
    """Result of an action: its plain-text message (or null) and how many records it ran on."""

    message: str | None
    count: int


class SpaConfig(_Contract):
    """Runtime config injected into index.html as `<script type="application/json" id="fs-config">`.

    Served before login, so it holds only what the login page needs (no version).
    """

    schema_version: Literal["1"]
    base_url: str
    api_url: str
    title: str
    #: Lists never skip this many rows: the last reachable page is
    #: ceil(max_list_offset / page_size).
    max_list_offset: int = Field(ge=1, le=10_000_000)
    #: The negotiated locale of this page (ADR-0025 §3).
    locale: str = "en"
    #: The admin's configured locales, in order; a switcher shows when there are several.
    locales: list[str] = Field(default_factory=lambda: ["en"])
    #: `Admin(title=)` per configured locale, resolved; empty when the title is one string.
    titles: dict[str, str] = Field(default_factory=dict)
    #: The theme's logo (ADR-0026 §5), an absolute app path such as
    #: `/admin/branding/logo.<hash>.png`; None without a logo.
    logo_url: str | None = None
    #: The theme's dark-mode logo when it differs from the logo; None otherwise.
    logo_dark_url: str | None = None
    #: `Admin(login_notice=)` per configured locale (ADR-0031 §1): plain text for
    #: the sign-in page, shown as a text node. Absent (empty) without a notice.
    login_notice: dict[str, str] = Field(default_factory=dict)


class LoginRequest(_Contract):
    """`POST /auth/login` body. The password never appears in repr or errors."""

    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    username: str = Field(min_length=1, max_length=MAX_USERNAME_LENGTH, pattern=USERNAME_PATTERN)
    password: str = Field(min_length=1, max_length=MAX_PASSWORD_LENGTH, repr=False)


class ChangePasswordRequest(_Contract):
    """`POST /auth/password` body. Passwords never appear in repr or errors."""

    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    current_password: str = Field(min_length=1, max_length=MAX_PASSWORD_LENGTH, repr=False)
    new_password: str = Field(min_length=1, max_length=MAX_PASSWORD_LENGTH, repr=False)


class SetPasswordRequest(_Contract):
    """`POST /models/{identity}/items/{pk}/password` body."""

    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    new_password: str = Field(min_length=1, max_length=MAX_PASSWORD_LENGTH, repr=False)


class ValidationIssue(_Contract):
    """One invalid input. Never echoes the submitted value."""

    loc: list[str | int]
    msg: str
    type: str


class ErrorBody(_Contract):
    """Error details: a list of issues for `validation_error`, otherwise null."""

    code: ErrorCode
    message: str
    details: list[ValidationIssue] | None


class ErrorResponse(_Contract):
    """Every non-2xx response body."""

    error: ErrorBody
