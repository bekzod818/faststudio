"""`ModelAdmin.uploads` and `Admin(storage=...)` validation (ADR-0023 §1, M43)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from pydantic import ValidationError
from sqlalchemy import Text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from faststudio import Admin, ConfigurationError, ModelAdmin, ModelUserBackend
from faststudio.fields import FieldAdapter
from faststudio.registry import RegisteredModel, label_field, resolve_model_admin
from faststudio.storage import LocalStorage, Upload
from tests._stubs import StubAuthBackend
from tests.factories.auth_models import AuthUser, PermBackend
from tests.factories.models import AdminUser, AllTypes


def _resolve(model: type[Any] = AllTypes, **options: Any) -> RegisteredModel:
    admin_class = type("UploadAdmin", (ModelAdmin,), options, model=model)
    return resolve_model_admin(admin_class, max_page_size=100)


def test_uploads_default_to_none() -> None:
    registered = _resolve()
    assert registered.uploads == {}
    assert all(spec.upload is None for spec in registered.field_specs.values())


def test_upload_fields_become_file_and_image_fields() -> None:
    photo, document = Upload(kind="image"), Upload(accept=("application/pdf",))
    registered = _resolve(uploads={"t_text": photo, "s_nolen": document})
    assert dict(registered.uploads) == {"t_text": photo, "s_nolen": document}
    image, file = registered.field_specs["t_text"], registered.field_specs["s_nolen"]
    assert (image.type, image.upload, image.max_length) == ("image", photo, None)
    assert (file.type, file.upload, file.max_length) == ("file", document, None)
    assert file.default is None


def test_upload_fields_are_listed_and_exported_but_never_sorted_or_labels() -> None:
    registered = _resolve(
        uploads={"s_nolen": Upload()},
        list_display=("id", "s_nolen", "s_len"),
        ordering=("s_len",),
        export_fields=("id", "s_nolen"),
    )
    assert "s_nolen" in registered.list_display
    assert "s_nolen" not in registered.sortable_fields
    assert registered.export_fields == ("id", "s_nolen")
    assert label_field(registered) == "s_len"


def test_read_only_upload_fields_are_allowed_but_never_written() -> None:
    registered = _resolve(uploads={"t_text": Upload()}, readonly_fields=("t_text",))
    assert registered.field_specs["t_text"].readonly
    assert "t_text" not in registered.update_schema.field_map.values()


def test_write_schemas_take_a_token_string() -> None:
    registered = _resolve(uploads={"t_text": Upload()})
    schema = registered.update_schema
    assert schema.model_validate({"t_text": "token"}).submitted() == {"t_text": "token"}
    assert schema.model_validate({"t_text": None}).submitted() == {"t_text": None}
    for bad in ({"name": "a.png"}, 42, "", "x" * 2049, "a\x00b"):
        with pytest.raises(ValidationError):
            schema.model_validate({"t_text": bad})


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ({"uploads": ["t_text"]}, "uploads must be a mapping"),
        ({"uploads": {"t_text": "image"}}, "faststudio.storage.Upload"),
        ({"uploads": {"missing": Upload()}}, "'missing' is not a visible column field"),
        ({"uploads": {"t_text": Upload()}, "exclude": ("t_text",)}, "not a visible column"),
        ({"uploads": {"s_len": Upload()}}, "String(133) or longer"),
        ({"uploads": {"e_strings": Upload()}}, "string or text column"),
        ({"uploads": {"id": Upload()}}, "primary key"),
        ({"uploads": {"fk_team": Upload()}}, "foreign key"),
        (
            {"uploads": {"t_text": Upload()}, "widgets": {"t_text": "code"}},
            "cannot have a widget",
        ),
        (
            {"uploads": {"t_text": Upload()}, "search_fields": ("t_text",)},
            "cannot be in search_fields",
        ),
        ({"uploads": {"t_text": Upload()}, "ordering": ("-t_text",)}, "cannot be in ordering"),
    ],
)
def test_invalid_uploads(options: dict[str, Any], message: str) -> None:
    with pytest.raises(ConfigurationError, match=re.escape(message)):
        _resolve(**options)


def test_adapted_columns_cannot_be_upload_fields() -> None:
    adapter = FieldAdapter(match=Text, field_type="text", to_python=str, to_wire=str)
    options = {"uploads": {"t_text": Upload()}}
    admin_class = type("UploadAdmin", (ModelAdmin,), options, model=AllTypes)
    with pytest.raises(ConfigurationError, match="field adapter"):
        resolve_model_admin(admin_class, max_page_size=100, adapters=(adapter,))


# ------------------------------------------------------------------- Admin level


def test_admin_storage_must_be_a_storage(
    app: FastAPI, engine: AsyncEngine, auth_backend: StubAuthBackend, secret_key: str
) -> None:
    with pytest.raises(ConfigurationError, match="storage must implement"):
        Admin(
            app,
            engine=engine,
            auth_backend=auth_backend,
            secret_key=secret_key,
            storage="/srv/uploads",  # type: ignore[arg-type]
        )


def test_uploads_need_a_storage(
    app: FastAPI, engine: AsyncEngine, auth_backend: StubAuthBackend, secret_key: str
) -> None:
    admin = Admin(app, engine=engine, auth_backend=auth_backend, secret_key=secret_key)
    admin_class = type(
        "UploadAdmin", (ModelAdmin,), {"uploads": {"t_text": Upload()}}, model=AllTypes
    )
    with pytest.raises(ConfigurationError, match=r"Admin\(storage=...\)"):
        admin.register(admin_class)


def test_uploads_register_with_a_storage(
    app: FastAPI,
    engine: AsyncEngine,
    auth_backend: StubAuthBackend,
    secret_key: str,
    tmp_path: Path,
) -> None:
    storage = LocalStorage(tmp_path)
    admin = Admin(
        app, engine=engine, auth_backend=auth_backend, secret_key=secret_key, storage=storage
    )
    admin_class = type(
        "UploadAdmin", (ModelAdmin,), {"uploads": {"t_text": Upload()}}, model=AllTypes
    )
    admin.register(admin_class)
    assert admin._storage is storage


@pytest.mark.parametrize("backend", ["account", "schema"])
def test_account_and_permission_models_cannot_declare_uploads(
    backend: str, secret_key: str, tmp_path: Path
) -> None:
    engine = create_async_engine("sqlite+aiosqlite://")
    auth: Any = ModelUserBackend(AdminUser) if backend == "account" else PermBackend()
    model: type[Any] = AdminUser if backend == "account" else AuthUser
    admin = Admin(
        FastAPI(),
        engine=engine,
        auth_backend=auth,
        secret_key=secret_key,
        storage=LocalStorage(tmp_path),
    )
    options = {"uploads": {"username": Upload()}, "exclude": ("password_hash",)}
    admin_class = type("AccountAdmin", (ModelAdmin,), options, model=model)
    with pytest.raises(ConfigurationError, match="admin accounts, groups or permissions"):
        admin.register(admin_class)
