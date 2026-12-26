"""Protected accounts with `contrib.auth` (ADR-0031 §2, #136; threat model T15).

Users, groups and permissions: the account's own groups and permissions, a
group admin with a `users` field (the reverse side), deleting a group or a
permission it is linked to, and what stays allowed (editing a group's
permissions).
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AsyncExitStack
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import insert, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine

from faststudio import Admin, hash_password
from faststudio.contrib.auth import (
    DatabaseAuthBackend,
    group_admin,
    permission_admin,
    user_admin,
)
from tests.factories.contrib_models import AUTH, ContribBase

ORIGIN = "https://testserver"
API = "/admin/api/v1"
PASSWORD = "a long staff passphrase"
NEW = "another long passphrase 3"
ROOT, KIOSK, STAFF = 1, 2, 3
READERS, WRITERS = 1, 2
VIEW, EDIT, DELETE = 1, 2, 3
#: Full-width capitals: protected through NFKC and case folding.
FULL_WIDTH_KIOSK = "\uff2b\uff29\uff2f\uff33\uff2b"


class UserAdmin(user_admin(AUTH)):  # type: ignore[misc]
    actions = ("delete_selected",)


class UsersGroupAdmin(group_admin(AUTH)):  # type: ignore[misc]
    """A group admin with the reverse side of the user's groups."""

    many_to_many = ("permissions", "users")
    actions = ("delete_selected",)


class DeletablePermissionAdmin(permission_admin(AUTH)):  # type: ignore[misc]
    can_delete = True


def _register(admin: Admin) -> None:
    admin.register(UserAdmin)
    admin.register(UsersGroupAdmin)
    admin.register(DeletablePermissionAdmin)


@pytest.fixture
async def db(tmp_path: Path) -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/contrib-protected.db")
    async with engine.begin() as conn:
        await conn.run_sync(ContribBase.metadata.create_all)
    hashed = hash_password(PASSWORD)
    async with AsyncSession(engine) as session:
        session.add_all(
            [
                AUTH.user(id=ROOT, username="root", password_hash=hashed, is_superuser=True),
                AUTH.user(id=KIOSK, username="kiosk", password_hash=hashed),
                AUTH.user(id=STAFF, username="staff", password_hash=hashed),
                AUTH.permission(id=VIEW, codename="notes.view", name="View notes"),
                AUTH.permission(id=EDIT, codename="notes.edit", name="Edit notes"),
                AUTH.permission(id=DELETE, codename="notes.delete", name="Delete notes"),
                AUTH.group(id=READERS, name="readers"),
                AUTH.group(id=WRITERS, name="writers"),
            ]
        )
        await session.flush()
        await session.execute(
            insert(AUTH.group_permissions), [{"group_id": READERS, "permission_id": VIEW}]
        )
        await session.execute(
            insert(AUTH.user_groups),
            [{"user_id": KIOSK, "group_id": READERS}, {"user_id": STAFF, "group_id": WRITERS}],
        )
        await session.execute(
            insert(AUTH.user_permissions), [{"user_id": KIOSK, "permission_id": EDIT}]
        )
        await session.commit()
    yield engine
    await engine.dispose()


@pytest.fixture
def own_admins() -> bool:
    """False: the backend registers its default admins (no reverse side)."""
    return True


@pytest.fixture
def admin(app: FastAPI, db: AsyncEngine, secret_key: str, own_admins: bool) -> Admin:
    backend = DatabaseAuthBackend(
        AUTH, protected_usernames=(FULL_WIDTH_KIOSK,), register_admins=not own_admins
    )
    instance = Admin(app, engine=db, auth_backend=backend, secret_key=secret_key)
    if own_admins:
        _register(instance)
    return instance


class Client:
    def __init__(self, http: httpx.AsyncClient) -> None:
        self.http = http

    def headers(self) -> dict[str, str]:
        return {"x-faststudio-csrf": self.http.cookies["faststudio_csrftoken"], "origin": ORIGIN}

    async def get(self, path: str) -> httpx.Response:
        return await self.http.get(f"{API}{path}")

    async def send(self, method: str, path: str, body: object = None) -> httpx.Response:
        return await self.http.request(method, f"{API}{path}", json=body, headers=self.headers())


SignIn = Callable[[str], Awaitable[Client]]


@pytest.fixture
async def sign_in(app: FastAPI, admin: Admin) -> AsyncIterator[SignIn]:
    del admin
    async with AsyncExitStack() as stack:

        async def _sign_in(username: str) -> Client:
            http = await stack.enter_async_context(
                httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url=ORIGIN)
            )
            await http.get(f"{API}/auth/me")
            response = await http.post(
                f"{API}/auth/login",
                json={"username": username, "password": PASSWORD},
                headers={
                    "x-faststudio-csrf": http.cookies["faststudio_csrftoken"],
                    "origin": ORIGIN,
                },
            )
            assert response.status_code == 200, response.text
            return Client(http)

        yield _sign_in


USERS = "/models/faststudio_user/items"
GROUPS = "/models/faststudio_group/items"
PERMISSIONS = "/models/faststudio_permission/items"


async def _state(db: AsyncEngine) -> tuple[object, ...]:
    async with AsyncSession(db) as session:
        rows = []
        for table in (
            AUTH.user.__table__,  # type: ignore[attr-defined]
            AUTH.group.__table__,  # type: ignore[attr-defined]
            AUTH.permission.__table__,  # type: ignore[attr-defined]
            AUTH.user_groups,
            AUTH.user_permissions,
            AUTH.group_permissions,
        ):
            rows.append(sorted(map(tuple, (await session.execute(select(table))).all())))
    return tuple(rows)


def _refused(response: httpx.Response) -> None:
    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "protected_account"


async def test_identities(sign_in: SignIn) -> None:
    root = await sign_in("root")
    identities = {model["identity"] for model in (await root.get("/meta")).json()["models"]}
    assert {"faststudio_user", "faststudio_group", "faststudio_permission"} <= identities


async def test_user_rows_flag_the_protected_account(sign_in: SignIn) -> None:
    root = await sign_in("root")
    items = (await root.get(USERS)).json()["items"]
    assert {row["pk"]: row["account_protected"] for row in items} == {
        "1": False,
        "2": True,
        "3": False,
    }
    groups = (await root.get(GROUPS)).json()["items"]
    assert not any(row["account_protected"] for row in groups)


@pytest.mark.parametrize(
    "body",
    [
        {"groups": []},
        {"groups": [READERS, WRITERS]},
        {"permissions": []},
        {"permissions": [EDIT, VIEW]},
        {"is_superuser": True},
        {"username": "kiosk-2"},
        {"email": "kiosk@example.com"},
    ],
)
async def test_its_own_row_groups_and_permissions_are_refused(
    sign_in: SignIn, db: AsyncEngine, body: dict[str, object]
) -> None:
    root = await sign_in("root")
    before = await _state(db)
    _refused(await root.send("PATCH", f"{USERS}/{KIOSK}", body))
    assert await _state(db) == before
    response = await root.send("PATCH", f"{USERS}/{STAFF}", body | {"username": "staff-2"})
    assert response.status_code == 200, response.text


@pytest.mark.parametrize(
    ("group", "users"),
    [(WRITERS, [STAFF, KIOSK]), (READERS, [])],
    ids=["add-it-to-a-group", "remove-it-from-a-group"],
)
async def test_the_reverse_side_of_its_groups_is_refused(
    sign_in: SignIn, db: AsyncEngine, group: int, users: list[int]
) -> None:
    root = await sign_in("root")
    before = await _state(db)
    _refused(await root.send("PATCH", f"{GROUPS}/{group}", {"users": users}))
    assert await _state(db) == before
    _refused(await root.send("POST", GROUPS, {"name": "kiosks", "users": [KIOSK]}))
    assert await _state(db) == before


async def test_other_group_memberships_are_allowed(sign_in: SignIn) -> None:
    root = await sign_in("root")
    response = await root.send("PATCH", f"{GROUPS}/{WRITERS}", {"users": [ROOT, STAFF]})
    assert response.status_code == 200, response.text
    response = await root.send("PATCH", f"{GROUPS}/{READERS}", {"users": [KIOSK, STAFF]})
    assert response.status_code == 200, response.text


async def test_editing_the_permissions_of_its_group_is_allowed(sign_in: SignIn) -> None:
    root = await sign_in("root")
    body = {"permissions": [VIEW, EDIT, DELETE], "name": "readers 2"}
    response = await root.send("PATCH", f"{GROUPS}/{READERS}", body)
    assert response.status_code == 200, response.text
    response = await root.send("PATCH", f"{GROUPS}/{READERS}", {"permissions": []})
    assert response.status_code == 200, response.text


@pytest.mark.parametrize("own_admins", [True, False], ids=["users-field", "default-admins"])
async def test_deleting_a_group_it_belongs_to_is_refused(
    sign_in: SignIn, db: AsyncEngine, own_admins: bool
) -> None:
    # The default admins link users to groups only from the user side.
    root = await sign_in("root")
    before = await _state(db)
    _refused(await root.send("DELETE", f"{GROUPS}/{READERS}"))
    if own_admins:
        body = {"pks": [str(WRITERS), str(READERS)]}
        path = "/models/faststudio_group/actions/delete_selected"
        _refused(await root.send("POST", path, body))
    assert await _state(db) == before
    assert (await root.send("DELETE", f"{GROUPS}/{WRITERS}")).status_code == 204


async def test_deleting_a_permission_it_holds_is_refused(sign_in: SignIn, db: AsyncEngine) -> None:
    root = await sign_in("root")
    before = await _state(db)
    _refused(await root.send("DELETE", f"{PERMISSIONS}/{EDIT}"))
    assert await _state(db) == before
    # Granted to its group, not to it: a permission question, not its own link.
    assert (await root.send("DELETE", f"{PERMISSIONS}/{VIEW}")).status_code == 204
    assert (await root.send("DELETE", f"{PERMISSIONS}/{DELETE}")).status_code == 204


async def test_deleting_it_is_refused(sign_in: SignIn, db: AsyncEngine) -> None:
    root = await sign_in("root")
    before = await _state(db)
    _refused(await root.send("DELETE", f"{USERS}/{KIOSK}"))
    body = {"pks": [str(STAFF), str(KIOSK)]}
    _refused(await root.send("POST", "/models/faststudio_user/actions/delete_selected", body))
    assert await _state(db) == before
    assert (await root.send("DELETE", f"{USERS}/{STAFF}")).status_code == 204


async def test_password_and_session_routes(sign_in: SignIn, db: AsyncEngine) -> None:
    root = await sign_in("root")
    kiosk = await sign_in("KIOSK")  # contrib.auth signs in by the normalized name
    before = await _state(db)
    body = {"new_password": NEW}
    _refused(await root.send("POST", f"{USERS}/{KIOSK}/password", body))
    capabilities = (await kiosk.get("/meta")).json()["capabilities"]
    assert capabilities == {"change_password": False, "sign_out_everywhere": False}
    change = {"current_password": PASSWORD, "new_password": NEW}
    _refused(await kiosk.send("POST", "/auth/password", change))
    _refused(await kiosk.send("POST", "/auth/sign-out-everywhere"))
    assert await _state(db) == before
    assert (await kiosk.get("/auth/me")).status_code == 200
    # The same routes for an account that is not protected.
    assert (await root.send("POST", f"{USERS}/{STAFF}/password", body)).status_code == 204
    capabilities = (await root.get("/meta")).json()["capabilities"]
    assert capabilities == {"change_password": True, "sign_out_everywhere": True}
    assert (await root.send("POST", "/auth/sign-out-everywhere")).status_code == 204
