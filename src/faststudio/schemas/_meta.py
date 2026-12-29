"""Build contract ``ModelMeta`` objects from registered models."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence

from faststudio._dashboard import ResolvedWidget
from faststudio._i18n import Text, localize, translate
from faststudio.auth.guard import AccountGuard
from faststudio.dashboard import Chart, Metric
from faststudio.introspection._fields import FieldSpec, JsonValue, Relation
from faststudio.introspection._filters import filter_kind
from faststudio.introspection._many import ManyToManyField
from faststudio.registry import RegisteredModel, Registry
from faststudio.schemas.contract import (
    MAX_SAFE_INTEGER,
    AccountMeta,
    ActionMeta,
    ChoiceMeta,
    ExportFormat,
    FieldMeta,
    FilterMeta,
    ModelMeta,
    PermissionsMeta,
    RelatedMeta,
    RelationMeta,
    UploadMeta,
    WidgetMeta,
)
from faststudio.storage import Upload

#: The value axis of a counting chart.
COUNT_LABEL = Text("dashboard.count")


def build_models_meta(
    registry: Registry,
    *,
    guard: AccountGuard | None = None,
    permissions: Mapping[str, PermissionsMeta] | None = None,
    set_password: bool = False,
    actions: Mapping[str, Collection[str]] | None = None,
    export_formats: Mapping[str, Sequence[ExportFormat]] | None = None,
    locale: str = "en",
) -> list[ModelMeta]:
    """Describe the registered models the admin may view, in registration order.

    `permissions` maps each viewable identity to the admin's permissions on it
    (ADR-0011 §5); ``None`` describes every model with its static flags.
    `actions` maps each identity to the names of the actions the admin may run
    (ADR-0015); ``None`` lists every action. `export_formats` maps each
    identity to the formats the admin may export (ADR-0022); a missing
    identity, or ``None``, lists none. Names, labels and action texts are in
    `locale` (ADR-0025 §5).
    """
    visible = None if permissions is None else frozenset(permissions)
    return [
        build_model_meta(
            registered,
            registry,
            guard=guard,
            permissions=None if permissions is None else permissions[registered.identity],
            visible=visible,
            set_password=set_password,
            actions=None if actions is None else actions.get(registered.identity, ()),
            export_formats=(
                () if export_formats is None else export_formats.get(registered.identity, ())
            ),
            locale=locale,
        )
        for registered in registry
        if visible is None or registered.identity in visible
    ]


def _account_meta(
    registered: RegisteredModel, guard: AccountGuard | None, *, set_password: bool
) -> AccountMeta | None:
    """List the guard's protected fields the form can show and send (ADR-0009)."""
    if guard is None or not guard.guards(registered.model):
        return None
    specs = registered.field_specs
    protected = [
        name
        for name in guard.protected_fields(registered.model)
        if name in specs and not specs[name].readonly
    ]
    flag = guard.admin_flag(registered.model)
    return AccountMeta(
        protected_fields=protected,
        admin_flag=flag
        if flag is not None and flag in specs and not specs[flag].readonly
        else None,
        set_password=set_password,
    )


def build_model_meta(
    registered: RegisteredModel,
    registry: Registry,
    *,
    guard: AccountGuard | None = None,
    permissions: PermissionsMeta | None = None,
    visible: frozenset[str] | None = None,
    set_password: bool = False,
    actions: Collection[str] | None = None,
    export_formats: Sequence[ExportFormat] = (),
    locale: str = "en",
) -> ModelMeta:
    """Describe one registered model for the SPA.

    Relations to models outside `visible` have no target and are readonly for
    this admin (A1): the existence check could otherwise probe a hidden model.
    """
    specs = registered.field_specs
    return ModelMeta(
        identity=registered.identity,
        name=translate(registered.name, locale),
        name_plural=translate(registered.name_plural, locale),
        icon=registered.icon,
        pk_field=registered.pk_field,
        pk_fields=list(registered.pk_fields),
        list_display=list(registered.list_display),
        search_fields=list(registered.search_fields),
        list_filter=[_filter_meta(field, specs[field], locale) for field in registered.list_filter],
        ordering=[f"-{f}" if desc else f for f, desc in registered.ordering],
        sortable_fields=list(registered.sortable_fields),
        page_size=registered.page_size,
        permissions=permissions
        or PermissionsMeta(
            view=True,
            create=registered.can_create,
            edit=registered.can_edit,
            delete=registered.can_delete,
        ),
        fields=[
            *(_field_meta(spec, registry, visible, locale) for spec in specs.values()),
            *(
                _many_meta(field, registry, visible, locale)
                for field in registered.many_to_many.values()
            ),
        ],
        account=_account_meta(
            registered,
            guard,
            set_password=set_password
            and (permissions.edit if permissions is not None else registered.can_edit),
        ),
        actions=[
            ActionMeta(
                name=found.name,
                label=translate(found.label, locale),
                placement=found.placement,
                confirm=None if found.confirm is None else translate(found.confirm, locale),
                destructive=found.destructive,
            )
            for found in registered.actions.values()
            if actions is None or found.name in actions
        ],
        related=_related_meta(registered, registry, visible, locale),
        export_formats=list(export_formats),
    )


def _related_meta(
    registered: RegisteredModel,
    registry: Registry,
    visible: Collection[str] | None,
    locale: str,
) -> list[RelatedMeta]:
    """Panels whose child is registered and viewable; others are absent (ADR-0021 §2)."""
    result: list[RelatedMeta] = []
    for panel in registered.related.values():
        child = registry.related_child(panel)
        if child is None or (visible is not None and child.identity not in visible):
            continue
        result.append(
            RelatedMeta(
                name=panel.name,
                label=translate(child.name_plural, locale),
                target_identity=child.identity,
                fk_field=panel.fk_field,
            )
        )
    return result


def _choices(spec: FieldSpec, locale: str) -> list[ChoiceMeta] | None:
    """Choices with labels in `locale` (`choice_labels`, ADR-0033); values never change."""
    if spec.choices is None:
        return None
    return [ChoiceMeta(value=c.value, label=translate(c.label, locale)) for c in spec.choices]


def _filter_meta(field: str, spec: FieldSpec, locale: str) -> FilterMeta:
    """`choices` is filled for `choice` only; a relation's target is in its `FieldMeta`."""
    kind = filter_kind(spec)
    if kind is None:  # pragma: no cover - refused at register()
        msg = f"list_filter: {field!r} has no filter kind"
        raise AssertionError(msg)
    choices = (_choices(spec, locale) or []) if kind == "choice" else []
    return FilterMeta(field=field, kind=kind, choices=choices)


def hidden_target(relation: Relation, registry: Registry, visible: frozenset[str] | None) -> bool:
    """Return True if the relation's target is registered but not viewable."""
    target = registry.target_of(relation.target)
    return target is not None and visible is not None and target.identity not in visible


def _relation_meta(
    relation: Relation, registry: Registry, visible: frozenset[str] | None
) -> RelationMeta:
    """Resolve the target model now: it may have been registered after the source."""
    target = registry.target_of(relation.target)
    if target is None or hidden_target(relation, registry, visible):
        return RelationMeta(target_identity=None, target_field=None, value_type=relation.value_type)
    return RelationMeta(
        target_identity=target.identity,
        target_field=target.pk_field,
        value_type=relation.value_type,
    )


def _safe_default(value: JsonValue) -> JsonValue:
    """Integer defaults JavaScript cannot represent exactly are not published."""
    if isinstance(value, int) and not isinstance(value, bool) and abs(value) > MAX_SAFE_INTEGER:
        return None
    return value


def _safe_int(value: int | None) -> int | None:
    return value if value is not None and abs(value) <= MAX_SAFE_INTEGER else None


def _upload_meta(upload: Upload) -> UploadMeta:
    return UploadMeta(
        max_bytes=upload.max_bytes,
        accept=None if upload.accept is None else list(upload.accept),
    )


def _field_meta(
    spec: FieldSpec, registry: Registry, visible: frozenset[str] | None, locale: str
) -> FieldMeta:
    hidden = spec.relation is not None and hidden_target(spec.relation, registry, visible)
    return FieldMeta(
        name=spec.name,
        label=translate(spec.label, locale),
        type=spec.type,
        nullable=spec.nullable,
        required=spec.required,
        readonly=spec.readonly or hidden,
        create_only=spec.create_only,
        primary_key=spec.primary_key,
        default=_safe_default(spec.default),
        has_default=spec.has_default,
        max_length=spec.max_length,
        min_value=_safe_int(spec.min_value),
        max_value=_safe_int(spec.max_value),
        choices=_choices(spec, locale),
        relation=_relation_meta(spec.relation, registry, visible) if spec.relation else None,
        timezone=spec.timezone,
        precision=spec.precision,
        scale=spec.scale,
        help_text=None if spec.help_text is None else translate(spec.help_text, locale),
        max_items=None,
        widget=spec.widget,
        upload=None if spec.upload is None else _upload_meta(spec.upload),
    )


def _many_meta(
    field: ManyToManyField, registry: Registry, visible: frozenset[str] | None, locale: str
) -> FieldMeta:
    """Describe an opted-in many-to-many field (ADR-0010): a list of target keys."""
    link = field.link
    relation = Relation(link.target_pk, link.value_type)
    return FieldMeta(
        name=field.name,
        label=translate(field.label, locale),
        type="many_to_many",
        nullable=False,
        required=False,
        readonly=field.readonly or hidden_target(relation, registry, visible),
        create_only=False,
        primary_key=False,
        default=[],
        has_default=True,
        max_length=None,
        min_value=None,
        max_value=None,
        choices=None,
        relation=_relation_meta(relation, registry, visible),
        timezone=None,
        precision=None,
        scale=None,
        help_text=None if field.help_text is None else translate(field.help_text, locale),
        max_items=field.max_items,
    )


def build_widgets_meta(
    widgets: Sequence[ResolvedWidget], locale: str = "en", default_locale: str = "en"
) -> list[WidgetMeta]:
    """Describe dashboard widgets the admin may see (ADR-0024 §5), in the given order.

    Titles and labels are in `locale`; a title mapping falls back to
    `default_locale`, then `en` (ADR-0025 §5).
    """
    result: list[WidgetMeta] = []
    for resolved in widgets:
        widget, registered = resolved.widget, resolved.registered
        common = {
            "id": str(resolved.index),
            "title": localize(widget.title, locale, default_locale),
            "identity": registered.identity,
        }
        if isinstance(widget, Metric):
            result.append(WidgetMeta(kind="metric", **common))
        elif isinstance(widget, Chart):
            specs = registered.field_specs
            result.append(
                WidgetMeta(
                    kind="chart",
                    chart_kind=widget.kind,
                    bucket=widget.bucket,
                    aggregate=widget.aggregate,
                    group_label=translate(specs[widget.group_by].label, locale),
                    value_label=translate(
                        COUNT_LABEL if widget.field is None else specs[widget.field].label, locale
                    ),
                    **common,
                )
            )
        else:
            result.append(WidgetMeta(kind="records", fields=list(resolved.fields), **common))
    return result
