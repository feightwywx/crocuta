from collections.abc import Callable
from dataclasses import dataclass
from typing import Generic, TypeVar
from uuid import UUID, uuid4

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel

from .hooks import Hooks, Operation

Record = TypeVar("Record", bound=BaseModel)


class CardConflict(Exception):
    pass


@dataclass(frozen=True)
class CardDefinition(Generic[Record]):
    model: type[Record]
    table: str
    columns: dict[str, str]
    key: str = "id"
    unique: tuple[str, ...] = ()
    nullable: tuple[str, ...] = ()
    name: str = "card"
    expose: bool = True
    management: bool = False


class CardStore(Generic[Record]):
    def __init__(self, dsn: str, definition: CardDefinition[Record],
                 module_id: str, hooks: Hooks):
        self._dsn = dsn
        self.definition = definition
        self.module_id = module_id
        self.hooks = hooks
        self._table = sql.Identifier(definition.table)
        self._key = sql.Identifier(definition.key)
        self._fields = tuple(definition.columns)
        self._columns = sql.SQL(", ").join(sql.Identifier(name) for name in self._fields)
        self._unique = definition.unique or (definition.key,)

    def operation(self, action: str) -> Operation:
        prefix = f"/api/{self.module_id}/cards/{self.definition.name}"
        endpoints = {
            "create": (("POST", prefix),),
            "read": (("GET", prefix), ("GET", prefix + "/{record_id}")),
            "update": (("PATCH", prefix + "/{record_id}"),),
            "delete": (("DELETE", prefix + "/{record_id}"),),
        }
        return Operation(
            self.module_id, "card", self.definition.name, action,
            management=self.definition.management,
            description=f"{action} {self.module_id}.{self.definition.name}",
            endpoints=endpoints[action] if self.definition.expose else (),
        )

    def _check(self, action: str) -> None:
        self.hooks.check(self.operation(action))

    def _initialize(self, conn: psycopg.Connection) -> None:
        columns = [sql.SQL("id uuid DEFAULT gen_random_uuid() PRIMARY KEY")]
        for name, data_type in self.definition.columns.items():
            nullability = sql.SQL("") if name in self.definition.nullable else sql.SQL(" NOT NULL")
            columns.append(sql.SQL("{} {}{}").format(
                sql.Identifier(name), sql.SQL(data_type), nullability,
            ))
        if self._unique != ("id",):
            columns.append(sql.SQL("UNIQUE ({})").format(
                sql.SQL(", ").join(sql.Identifier(name) for name in self._unique)
            ))
        conn.execute(sql.SQL("CREATE TABLE IF NOT EXISTS {} ({})").format(
            self._table, sql.SQL(", ").join(columns)
        ))

    def _record(self, row) -> Record:
        return self.definition.model.model_validate({name: row[name] for name in self._fields})

    def _saved(self, row):
        if row is None:
            return None
        return {"id": row["id"], **self._record(row).model_dump(mode="json")}

    def _values(self, record: Record) -> list:
        data = record.model_dump()
        return [
            Jsonb(data[name]) if kind == "jsonb" and data[name] is not None else data[name]
            for name, kind in self.definition.columns.items()
        ]

    def _where(self, filters: dict) -> tuple:
        condition = sql.SQL(" AND ").join(
            sql.SQL("{} = %s").format(sql.Identifier(name)) for name in filters
        )
        return condition, list(filters.values())

    def _find(self, filters: dict):
        condition, values = self._where(filters)
        statement = sql.SQL("SELECT id, {} FROM {} WHERE {}").format(
            self._columns, self._table, condition
        )
        with psycopg.connect(self._dsn, row_factory=dict_row) as conn:
            return conn.execute(statement, values).fetchone()

    def get(self, key) -> Record | None:
        self._check("read")
        row = self._find({self.definition.key: key})
        return self._record(row) if row is not None else None

    def find_one(self, filters: dict) -> Record | None:
        self._check("read")
        row = self._find(filters)
        return self._record(row) if row is not None else None

    def get_id(self, record_id: UUID) -> dict | None:
        self._check("read")
        return self._saved(self._find({"id": record_id}))

    def find_id(self, filters: dict) -> UUID | None:
        self._check("read")
        condition, values = self._where(filters)
        query = sql.SQL("SELECT id FROM {} WHERE {}").format(self._table, condition)
        with psycopg.connect(self._dsn) as conn:
            row = conn.execute(query, values).fetchone()
        return row[0] if row else None

    def _list_rows(self, filters: dict | None = None) -> list[dict]:
        self._check("read")
        where, values = sql.SQL(""), []
        if filters:
            condition, values = self._where(filters)
            where = sql.SQL(" WHERE {}").format(condition)
        statement = sql.SQL("SELECT id, {} FROM {}{} ORDER BY {}").format(
            self._columns, self._table, where, self._key
        )
        with psycopg.connect(self._dsn, row_factory=dict_row) as conn:
            return conn.execute(statement, values).fetchall()

    def list_ids(self, filters: dict | None = None) -> list[dict]:
        return [self._saved(row) for row in self._list_rows(filters)]

    def list(self) -> list[Record]:
        return [self._record(row) for row in self._list_rows()]

    def _insert(self, record: Record, record_id: UUID, conflict: bool) -> dict:
        self._check("create")
        values = [record_id, *self._values(record)]
        unique = sql.SQL(", ").join(sql.Identifier(name) for name in self._unique)
        clause = sql.SQL("ON CONFLICT ({}) DO NOTHING").format(unique) if conflict else sql.SQL("")
        statement = sql.SQL("""
            INSERT INTO {} (id, {}) VALUES ({}) {} RETURNING id, {}
            """).format(self._table, self._columns,
                        sql.SQL(", ").join(sql.Placeholder() for _ in values),
                        clause, self._columns)
        with psycopg.connect(self._dsn, row_factory=dict_row) as conn:
            row = conn.execute(statement, values).fetchone()
            if row is None:
                self._check("read")
                data = record.model_dump()
                data["id"] = record_id
                condition, lookup = self._where({name: data[name] for name in self._unique})
                row = conn.execute(sql.SQL("SELECT id, {} FROM {} WHERE {}").format(
                    self._columns, self._table, condition
                ), lookup).fetchone()
            return self._saved(row)

    def create(self, record: Record, *, record_id: UUID | None = None) -> dict:
        return self._insert(record, record_id or uuid4(), conflict=False)

    def create_or_get_id(self, record: Record) -> dict:
        return self._insert(record, uuid4(), conflict=True)

    def create_or_get(self, record: Record) -> Record:
        saved = self.create_or_get_id(record)
        return self.definition.model.model_validate({name: saved[name] for name in self._fields})

    def _patch(self, column, key, changes: dict, matches: Callable[[Record], bool] | None = None):
        self._check("update")
        with psycopg.connect(self._dsn, row_factory=dict_row) as conn:
            row = conn.execute(sql.SQL(
                "SELECT id, {} FROM {} WHERE {} = %s FOR UPDATE"
            ).format(self._columns, self._table, column), (key,)).fetchone()
            if row is None:
                return None
            current = self._record(row)
            if matches is not None and not matches(current):
                raise CardConflict
            data = current.model_dump()
            data.update(changes)
            record = self.definition.model.model_validate(data)
            assignments = sql.SQL(", ").join(
                sql.SQL("{} = %s").format(sql.Identifier(name)) for name in self._fields
            )
            row = conn.execute(sql.SQL(
                "UPDATE {} SET {} WHERE id = %s RETURNING id, {}"
            ).format(self._table, assignments, self._columns),
                [*self._values(record), row["id"]]).fetchone()
            return row

    def patch(self, key, changes: dict, *, matches: Callable[[Record], bool] | None = None) -> Record | None:
        row = self._patch(self._key, key, changes, matches)
        return self._record(row) if row is not None else None

    def update(self, record_id: UUID, changes: dict) -> dict | None:
        return self._saved(self._patch(sql.Identifier("id"), record_id, changes))

    def delete(self, record_id: UUID) -> bool:
        self._check("delete")
        with psycopg.connect(self._dsn) as conn:
            return conn.execute(sql.SQL("DELETE FROM {} WHERE id = %s").format(
                self._table
            ), (record_id,)).rowcount == 1
