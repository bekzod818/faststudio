# SQLModel

[SQLModel](https://sqlmodel.tiangolo.com/) table models (`table=True`) are
SQLAlchemy declarative models, so FastStudio registers them like any other
model. FastStudio does not depend on SQLModel, and its core never imports
it: it reads the SQLAlchemy columns, relationships and constraints that
SQLModel generates.

Tested with SQLModel 0.0.51, on SQLite, PostgreSQL and MySQL, with async
engines and with sync engines ([Synchronous engines](configuration.md#synchronous-engines)).
[`examples/sqlmodel`](https://github.com/bekzod818/faststudio/blob/main/examples/sqlmodel/README.md) is a runnable app.

## Setup

```python
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import create_async_engine
from sqlmodel import Field, Relationship, SQLModel

from faststudio import Admin, ModelAdmin, ModelUserBackend


class User(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    username: str = Field(max_length=150, unique=True)
    password_hash: str = Field(max_length=255)
    is_active: bool = True
    is_admin: bool = False


class Team(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(max_length=80, unique=True)
    heroes: list["Hero"] = Relationship(back_populates="team")


class Hero(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(max_length=80, index=True)
    team_id: int | None = Field(default=None, foreign_key="team.id")
    team: Team | None = Relationship(back_populates="heroes")


class HeroAdmin(ModelAdmin, model=Hero):
    list_display = ("id", "name", "team_id")
    search_fields = ("name",)


app = FastAPI()
engine = create_async_engine("sqlite+aiosqlite:///./app.db")
admin = Admin(app, engine=engine, auth_backend=ModelUserBackend(User))
admin.register(HeroAdmin)
```

Pass `engine=`: FastStudio's own sessions are then SQLAlchemy's
`AsyncSession` (see [Sessions](#sessions)). A sync engine from
`sqlmodel.create_engine(...)` works too.

## What works

| SQLModel field | Column | In the admin |
|---|---|---|
| `name: str`, `str \| None` | `AutoString` | string; searchable; at most 255 characters (see [Caveats](#caveats)) |
| `Field(max_length=50)` | `AutoString(length=50)` | string with `max_length` 50 |
| `id: int \| None = Field(default=None, primary_key=True)` | `INTEGER` key | numbered by the database, read-only |
| `int`, `float`, `bool`, `Decimal`, `date` | `Integer`, `Float`, `Boolean`, `Numeric`, `Date` | the matching field types |
| an `enum.Enum` | `Enum` | a choice of the member names; usable in `list_filter` |
| `uuid.UUID` | `Uuid` | uuid |
| `NaiveDatetime`, or `sa_type=DateTime(timezone=True)` | `DateTime` | datetime |
| `datetime` | SQLModel's `UTCDateTime` | read-only, until you add the adapter below |
| `Field(sa_column=Column(JSON))`, `Field(sa_type=JSON)` | `JSON` | json |
| `Field(sa_column=Column(...))` | your column | as for any SQLAlchemy column |
| `Field(foreign_key="team.id")` | a foreign key | a relation field (choices, labels) |
| `Relationship(...)` to a list, one-to-many | - | a [related panel](configuration.md#related-panels) with `related = ("heroes",)` |
| `Relationship(link_model=...)` | the link table | a [many-to-many field](configuration.md#many-to-many-fields) with `many_to_many = ("powers",)` |
| `default=...`, `default_factory=...` | the column default | applied when a field is left empty on create |
| `X \| None` | nullable | optional, can be cleared |

A link model whose only columns are the two foreign keys (the usual SQLModel
link model, with both as primary key) is a plain association table, so the
many-to-many field works from both sides.

### `datetime` fields

SQLModel stores a plain `datetime` field as its own `UTCDateTime` type,
which turns values into UTC on the way in and out. FastStudio shows types
that convert values read-only, because it cannot tell what such a type
stores (see [Field adapters and widgets](configuration.md#field-adapters-and-widgets)).
Pick one of these:

- map `UTCDateTime` with a [field adapter](configuration.md#field-adapters-and-widgets).
  The admin then shows and edits the values as UTC:

  ```python
  from datetime import UTC, datetime

  from sqlmodel.sql.sqltypes import UTCDateTime

  from faststudio.fields import FieldAdapter


  def _from_wire(value: datetime) -> datetime:
      return value.replace(tzinfo=UTC)  # the admin sends naive UTC values


  def _to_wire(value: datetime) -> str:
      return value.astimezone(UTC).replace(tzinfo=None).isoformat()


  UTC_DATETIME = FieldAdapter(
      match=UTCDateTime,
      field_type="datetime",
      to_python=_from_wire,
      to_wire=_to_wire,
      supports=frozenset({"order"}),
  )
  admin = Admin(app, engine=engine, auth_backend=backend, field_adapters=[UTC_DATETIME])
  ```

- or declare the column yourself: `Field(sa_type=DateTime(timezone=True))`
  for aware values, or annotate the field `NaiveDatetime` for naive ones.

### Help text

FastStudio shows `ModelAdmin.help_texts` under a form field, else the
column's comment. SQLModel's `Field(description=...)` is Pydantic metadata
and never reaches the column, and FastStudio does not read it: help text is
sent to the browser, so publishing it is your choice. Either set the comment
on the column:

```python
motto: str = Field(default="", sa_column_kwargs={"comment": "Shown on the hero card."})
bio: str | None = Field(default=None, sa_column=Column(Text, comment="Public profile."))
```

or opt in to the descriptions with `help_texts` (an entry wins over the
comment):

```python
class HeroAdmin(ModelAdmin, model=Hero):
    help_texts = {n: f.description for n, f in Hero.model_fields.items() if f.description}
```

Registration checks each text as it checks labels, so filter the
comprehension when needed:
- an entry for an excluded field is refused;
- a text longer than 500 characters is refused;
- a line break, tab or other control character is refused, so a multi-line
  description must be joined into one line first, for example with
  `" ".join(f.description.split())`.

## Sessions

SQLModel's session classes deprecate `execute()` in favour of `exec()`.
FastStudio's queries call `execute()`, so:

| `Admin(...)` | Result |
|---|---|
| `engine=` (async or sync engine) | Recommended. FastStudio uses SQLAlchemy's `AsyncSession`. |
| `session_maker=sessionmaker(engine, class_=sqlmodel.Session)` (sync) | Works without warnings: SQLModel marks this `execute()` deprecated for type checkers only. Your `Session` class and its listeners are kept ([Synchronous engines](configuration.md#synchronous-engines)). |
| `session_maker=async_sessionmaker(engine, class_=sqlmodel.ext.asyncio.session.AsyncSession)` | Works, but every FastStudio query emits a `DeprecationWarning`, which test runners show (and fail on with `-W error`). FastStudio logs a warning once when the admin is built. |

FastStudio uses your `async_sessionmaker` as it is, so it never swaps your
session class and loses what your class adds. To silence the warnings,
pass `engine=`, or an `async_sessionmaker` of SQLAlchemy's `AsyncSession`.
Your own code can keep using SQLModel's sessions and `exec()`.

[Actions](auth.md#actions) receive SQLAlchemy's `AsyncSession`: use
`await session.execute(...)` or `await session.scalars(...)` there, not
`exec()`.

## Caveats

- **Pydantic validation does not run.** SQLModel table models skip
  validation, and FastStudio validates writes from the columns: type,
  nullability, length, choices, integer range. Constraints that exist only
  in Pydantic (`Field(gt=0)`, `pattern=`, `EmailStr`) are not enforced by
  the admin. Add database constraints (`CheckConstraint`, `UniqueConstraint`)
  for rules that must hold.
- **Set `max_length` on every `str` field.** Without it, SQLModel creates
  a `VARCHAR(255)` on MySQL and MariaDB and an unbounded `VARCHAR` elsewhere.
  FastStudio publishes and enforces the smallest of these, 255, on every
  database, so the admin never writes a value MySQL would refuse (in strict
  SQL mode) or silently truncate (without it). Your own code is not held to
  that limit; with `max_length`, the column, the form and the validation
  agree.
- **Secret columns become editable.** `str` columns such as
  `password_hash` are now strings, not read-only. `exclude` password hashes
  and other secrets in every `ModelAdmin` that registers such a model,
  for example a user model.
- **One shared metadata.** Every table model of the process lives in
  `SQLModel.metadata`; create your tables with your migrations, or with
  `SQLModel.metadata.create_all(...)` on the engine they belong to.
- **Only table models.** Models without `table=True` have no mapper and
  cannot be registered.
