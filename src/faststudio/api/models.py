"""Read API: metadata, lists, single records, relation choices and delete previews."""

from __future__ import annotations

from decimal import Decimal

from fastapi import APIRouter, Depends, Request
from sqlalchemy import ColumnElement, and_
from sqlalchemy.ext.asyncio import AsyncSession

from faststudio._i18n import Text, scope_locale
from faststudio.api import _protected
from faststudio.api._authz import Perms, allowed, require, resolve_permissions, viewable
from faststudio.api._deps import DbSession, ModelDep
from faststudio.api._export import available_formats
from faststudio.api._many import link_counts
from faststudio.api._paths import API_PREFIX
from faststudio.api._records import detail_row, load_or_404
from faststudio.api._scope import Scope
from faststudio.api._serialize import (
    encode_pk,
    format_label,
    parse_pk,
    relation_labels,
    to_row,
)
from faststudio.api.actions import action_allowed
from faststudio.api.auth import CurrentUser, current_user, get_context
from faststudio.api.dashboard import visible_widgets
from faststudio.api.errors import ApiError
from faststudio.api.export import export_allowed
from faststudio.auth.capabilities import ALL
from faststudio.introspection._filters import filter_kind
from faststudio.query._keys import fits_numeric
from faststudio.query._list import (
    children_criterion,
    choices_statements,
    label_statement,
    list_statements,
)
from faststudio.query._params import parse_choices_params, parse_list_params
from faststudio.registry import RegisteredModel
from faststudio.schemas._meta import build_models_meta, build_widgets_meta
from faststudio.schemas.contract import (
    SCHEMA_VERSION,
    CapabilitiesMeta,
    ChoiceMeta,
    ChoicesResponse,
    LinkCountsResponse,
    ListResponse,
    MetaResponse,
    PermissionsMeta,
    Row,
    UserMeta,
)

# Every route resolves the admin's permissions first (ADR-0011 §5; route test).
router = APIRouter(
    prefix=API_PREFIX, dependencies=[Depends(current_user), Depends(resolve_permissions)]
)


@router.get("/meta", response_model=MetaResponse)
async def meta(
    request: Request, user: CurrentUser, perms: Perms, session: DbSession
) -> MetaResponse:
    """Describe the models the admin may view, with their permissions on each, and the widgets."""
    # Imported here: `faststudio/__init__.py` (the version's single source) imports the app.
    from faststudio import __version__  # noqa: PLC0415

    context = get_context(request)
    locale = scope_locale(request.scope)
    context.dashboard.warn_unregistered_once()
    guard = context.capabilities.account_guard
    password_endpoints = context.capabilities.password_endpoints
    change_password = password_endpoints
    sign_out_everywhere = context.capabilities.session_revocation is not None
    # Both routes refuse a protected account (ADR-0031 §2): so does the SPA.
    if (change_password or sign_out_everywhere) and await _protected.protected_ids(
        request, session, [user.id]
    ):
        change_password = sign_out_everywhere = False
    permissions = {
        registered.identity: PermissionsMeta(
            view=True,
            create=await allowed(request, registered, "create"),
            edit=await allowed(request, registered, "edit"),
            delete=await allowed(request, registered, "delete"),
        )
        for registered in context.registry
        if registered.identity in await viewable(request)
    }
    actions = {
        registered.identity: [
            found.name
            for found in registered.actions.values()
            if await action_allowed(request, registered, found, permissions[registered.identity])
        ]
        for registered in context.registry
        if registered.identity in permissions
    }
    return MetaResponse(
        schema_version=SCHEMA_VERSION,
        version=__version__,
        title=context.settings.title_for(locale),
        show_powered_by=context.settings.show_powered_by,
        max_action_keys=context.settings.max_action_keys,
        max_export_rows=context.settings.max_export_rows,
        user=UserMeta(id=user.id, username=user.username),
        models=build_models_meta(
            context.registry,
            guard=guard,
            permissions=permissions,
            set_password=password_endpoints and perms is ALL,
            actions=actions,
            export_formats={
                registered.identity: list(available_formats())
                for registered in context.registry
                if registered.identity in permissions and await export_allowed(request, registered)
            },
            locale=locale,
        ),
        capabilities=CapabilitiesMeta(
            change_password=change_password,
            sign_out_everywhere=sign_out_everywhere,
        ),
        dashboard=build_widgets_meta(
            await visible_widgets(request), locale, context.settings.default_locale
        ),
    )


@router.get("/models/{identity}/items", response_model=ListResponse)
async def list_items(request: Request, registered: ModelDep, session: DbSession) -> ListResponse:
    """Return a page of records with search, filters and sorting from the allowlists."""
    await require(request, registered, "view")
    context = get_context(request)
    settings = context.settings
    params = parse_list_params(
        request.query_params.multi_items(),
        registered,
        settings.max_page_size,
        max_list_offset=settings.max_list_offset,
    )
    scope = Scope(request)
    criterion = await scope.where(registered)
    if params.related is not None:
        children = await _children_of(request, session, registered, params.related, scope)
        criterion = and_(criterion, children)
    page_query, count_query = list_statements(registered, params, criterion)
    rows = (await session.execute(page_query)).scalars().all()
    total = (await session.execute(count_query)).scalar_one()
    fields = registered.list_display
    flagged: frozenset[str] = frozenset()
    if _protected.covers(request, registered.model):  # one call for the page (ADR-0031 §2)
        accounts = [str(getattr(obj, registered.pk_field)) for obj in rows]
        flagged = await _protected.protected_ids(request, session, accounts)
    labels = await relation_labels(
        session,
        context.registry,
        registered,
        rows,
        fields,
        visible=await viewable(request),
        scope=scope,
    )
    return ListResponse(
        items=[
            to_row(
                registered,
                obj,
                fields,
                label,
                account_protected=str(getattr(obj, registered.pk_field)) in flagged,
            )
            for obj, label in zip(rows, labels, strict=True)
        ],
        total=total,
        page=params.page,
        page_size=params.page_size,
    )


async def _children_of(
    request: Request,
    session: AsyncSession,
    child: RegisteredModel,
    related: tuple[str, str, str],
    scope: Scope,
) -> ColumnElement[bool]:
    """Return `fk == parent key` for a related panel, checking the parent (ADR-0021 §3).

    The parent goes through the checks `retrieve_item` applies: the view
    permission (403), the parent's visibility and the view hook on the record
    (404, like a missing parent), so a panel cannot probe hidden parents.
    """
    identity, name, raw_key = related
    registry = get_context(request).registry
    try:
        parent = registry.get(identity)
    except KeyError:
        parent = None
    if parent is None:
        raise ApiError(400, "invalid_query", Text("query.related_panel"))
    # Before the panel lookup: without parent view, its panels stay unknown.
    await require(request, parent, "view")
    panel = parent.related.get(name)
    if panel is None or registry.related_child(panel) is not child:
        raise ApiError(400, "invalid_query", Text("query.related_panel"))
    obj = await load_or_404(session, parent, raw_key, await scope.where(parent))
    if not await allowed(request, parent, "view", obj):
        raise ApiError(404, "not_found")
    return children_criterion(child, panel.fk_field, getattr(obj, parent.pk_field))


@router.get("/models/{identity}/items/{pk}", response_model=Row)
async def retrieve_item(request: Request, registered: ModelDep, pk: str, session: DbSession) -> Row:
    """Return one record with all visible fields.

    A record outside the admin's visibility (ADR-0014), or one the view hook
    refuses, is a 404, like a missing one.
    """
    await require(request, registered, "view")
    scope = Scope(request)
    obj = await load_or_404(session, registered, pk, await scope.where(registered))
    if not await allowed(request, registered, "view", obj):
        raise ApiError(404, "not_found")
    registry = get_context(request).registry
    flagged = False
    if _protected.covers(request, registered.model):
        account = str(getattr(obj, registered.pk_field))
        flagged = account in await _protected.protected_ids(request, session, [account])
    return await detail_row(
        session,
        registry,
        registered,
        obj,
        await viewable(request),
        scope=scope,
        account_protected=flagged,
    )


@router.get("/models/{identity}/items/{pk}/links", response_model=LinkCountsResponse)
async def item_links(
    request: Request, registered: ModelDep, pk: str, session: DbSession
) -> LinkCountsResponse:
    """Count the many-to-many links deleting this record would remove (ADR-0010 §6).

    For the delete confirmation, so it needs the delete permission (on the
    record too). Lists every affected opted-in field, also those with no links,
    except fields of models the admin may not view.
    """
    await require(request, registered, "delete")
    obj = await load_or_404(session, registered, pk, await Scope(request).where(registered))
    if registered.identity in await viewable(request) and not await allowed(
        request, registered, "view", obj
    ):
        raise ApiError(404, "not_found")  # hidden from retrieve, so hidden here too
    await require(request, registered, "delete", obj)
    registry = get_context(request).registry
    pk_value = getattr(obj, registered.pk_field)
    counts = await link_counts(
        session,
        registry,
        registered,
        pk_value,
        await viewable(request),
        locale=scope_locale(request.scope),
    )
    return LinkCountsResponse(items=counts)


@router.get("/models/{identity}/fields/{field}/choices", response_model=ChoicesResponse)
async def choices(
    request: Request, registered: ModelDep, field: str, session: DbSession
) -> ChoicesResponse:
    """Return options for a relation field whose target model is registered.

    Forms need create or edit on this model; a `relation` filter in
    `list_filter` needs only view (ADR-0032 §3). A view-only admin asking
    about any other field gets 403, so names are not probed. View on the
    target is always needed (else 403; A1). `value` returns one choice, after
    the target's scope and its object-level view hook (404 otherwise).
    """
    if not (
        await allowed(request, registered, "create") or await allowed(request, registered, "edit")
    ):
        spec = registered.field_specs.get(field) if field in registered.list_filter else None
        if spec is None or filter_kind(spec) != "relation":
            raise ApiError(403, "forbidden")
        await require(request, registered, "view")
    registry = get_context(request).registry
    spec = registered.field_specs.get(field)
    many = registered.many_to_many.get(field)
    if spec is not None and spec.relation is not None:
        target = registry.target_of(spec.relation.target)
    elif many is not None:  # a many-to-many field picks keys of its target (ADR-0010)
        target = registry.target_of(many.link.target_pk)
    else:
        target = None
    if target is None:
        raise ApiError(404, "not_found")
    if target.identity not in await viewable(request):
        raise ApiError(403, "forbidden")
    page, q, value = parse_choices_params(
        request.query_params.multi_items(),
        max_list_offset=get_context(request).settings.max_list_offset,
    )
    criterion = await Scope(request).where(target)
    if value is not None:
        return await _one_choice(request, session, target, value, criterion)
    page_query, count_query = choices_statements(target, q, page, criterion)
    total = (await session.execute(count_query)).scalar_one()
    result = await session.execute(page_query)
    return ChoicesResponse(
        items=[
            ChoiceMeta(value=encode_pk(pk), label=format_label(pk, label))
            for pk, label in result.all()
        ],
        total=total,
    )


async def _one_choice(
    request: Request,
    session: AsyncSession,
    target: RegisteredModel,
    value: str,
    criterion: ColumnElement[bool],
) -> ChoicesResponse:
    """Return the choice of one key of `target`, checked like `retrieve_item` (ADR-0032 §3).

    A missing key, a row outside the scope and a row the view hook refuses are
    the same 404, so the lookup is no oracle on keys. A decimal key the
    target's column cannot hold (more digits than its precision or scale)
    is a 404 before any SQL: bound with the column's type it would be
    rounded onto another key or overflow in the driver.
    """
    spec = target.field_specs.get(target.pk_field)
    if spec is not None and spec.type == "decimal":
        key = parse_pk(target, value)
        if isinstance(key, Decimal) and not fits_numeric(key, spec.precision, spec.scale):
            raise ApiError(404, "not_found")
    obj = await load_or_404(session, target, value, criterion)
    if not await allowed(request, target, "view", obj):
        raise ApiError(404, "not_found")
    pk = getattr(obj, target.pk_field)
    row = (await session.execute(label_statement(target, [pk], criterion))).first()
    if row is None:  # pragma: no cover - deleted since it was loaded
        raise ApiError(404, "not_found")
    return ChoicesResponse(
        items=[ChoiceMeta(value=encode_pk(row[0]), label=format_label(row[0], row[1]))],
        total=1,
    )
