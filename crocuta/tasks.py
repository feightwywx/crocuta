import json
from datetime import datetime
from io import BytesIO
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID, uuid4
from zipfile import ZIP_DEFLATED, ZipFile

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field, ValidationInfo, field_validator

TaskType = Literal["dockerfile", "command"]


class TaskDefinition(BaseModel):
    key: str
    name: str
    description: str
    type: TaskType | None
    entrypoint: Annotated[list[str], Field(min_length=1)] | None = None

    @field_validator("entrypoint", mode="before")
    @classmethod
    def ignore_dockerfile_entrypoint(cls, entrypoint: object, info: ValidationInfo) -> object:
        return None if info.data.get("type") == "dockerfile" else entrypoint

    @field_validator("entrypoint")
    @classmethod
    def validate_entrypoint(cls, entrypoint: list[str] | None) -> list[str] | None:
        if entrypoint is not None and not entrypoint[0].strip():
            raise ValueError("The entrypoint must name an executable.")
        return entrypoint


class StoredTask(TaskDefinition):
    payload: bytes | None


class TaskRun(BaseModel):
    id: UUID
    task_key: str
    status: Literal["queued", "running", "succeeded", "failed"]
    started_at: datetime
    finished_at: datetime | None
    artifact: str | None
    error: str | None


class RunResult(BaseModel):
    artifact: str | None = None
    error: str | None = None


class TaskStore:
    def __init__(self, dsn: str):
        self.dsn = dsn

    def initialize(self, conn: psycopg.Connection) -> None:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS sys_task_definition (
                id uuid DEFAULT gen_random_uuid() PRIMARY KEY,
                key text NOT NULL UNIQUE,
                name text NOT NULL,
                description text NOT NULL,
                type text CHECK (type IN ('dockerfile', 'command')),
                entrypoint jsonb,
                payload bytea
            )
            """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS sys_task_run (
                id uuid PRIMARY KEY,
                task_key text NOT NULL REFERENCES sys_task_definition (key),
                status text NOT NULL,
                started_at timestamptz NOT NULL DEFAULT now(),
                finished_at timestamptz,
                artifact text,
                error text,
                CONSTRAINT sys_task_run_state_check
                    CHECK (status IN ('queued', 'running', 'succeeded', 'failed'))
            )
            """)
        conn.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS one_inflight_run_per_task
            ON sys_task_run (task_key) WHERE status IN ('queued', 'running')
            """)
        seed_tasks(conn)
        conn.execute("""
            UPDATE sys_task_run SET status = 'failed', finished_at = now(),
                error = 'Crocuta restarted before recording the task result.'
            WHERE status = 'running'
            """)

    def list_definitions(self) -> list[TaskDefinition]:
        with psycopg.connect(self.dsn, row_factory=dict_row) as conn:
            rows = conn.execute("""
                SELECT key, name, description, type, entrypoint FROM sys_task_definition ORDER BY key
                """).fetchall()
        return [TaskDefinition.model_validate(row) for row in rows]

    def get_definition(self, key: str) -> StoredTask | None:
        with psycopg.connect(self.dsn, row_factory=dict_row) as conn:
            row = conn.execute("SELECT * FROM sys_task_definition WHERE key = %s", (key,)).fetchone()
        return StoredTask.model_validate(row) if row else None

    def start(self, task_key: str) -> TaskRun | None:
        with psycopg.connect(self.dsn, row_factory=dict_row) as conn:
            row = conn.execute(
                """
                INSERT INTO sys_task_run (id, task_key, status) VALUES (%s, %s, 'queued')
                ON CONFLICT (task_key) WHERE status IN ('queued', 'running') DO NOTHING
                RETURNING *
                """,
                (uuid4(), task_key),
            ).fetchone()
        return TaskRun.model_validate(row) if row else None

    def claim(self) -> tuple[UUID, bytes, TaskType | None, list[str] | None] | None:
        with psycopg.connect(self.dsn) as conn:
            return conn.execute("""
                WITH next_run AS (
                    SELECT id FROM sys_task_run WHERE status = 'queued'
                    ORDER BY started_at, id LIMIT 1 FOR UPDATE SKIP LOCKED
                )
                UPDATE sys_task_run AS run SET status = 'running', started_at = now()
                FROM next_run, sys_task_definition AS task
                WHERE run.id = next_run.id AND task.key = run.task_key
                RETURNING run.id, COALESCE(task.payload, ''::bytea), task.type, task.entrypoint
                """).fetchone()

    def get_run(self, run_id: UUID) -> TaskRun | None:
        with psycopg.connect(self.dsn, row_factory=dict_row) as conn:
            row = conn.execute("SELECT * FROM sys_task_run WHERE id = %s", (run_id,)).fetchone()
        return TaskRun.model_validate(row) if row else None

    def finish(self, run_id: UUID, *, artifact: str | None = None, error: str | None = None) -> bool:
        status = "failed" if error is not None else "succeeded"
        with psycopg.connect(self.dsn) as conn:
            updated = conn.execute(
                """
                UPDATE sys_task_run SET status = %s, finished_at = now(), artifact = %s, error = %s
                WHERE id = %s AND status = 'running'
                """,
                (status, artifact, error, run_id),
            ).rowcount
        return updated == 1


def seed_tasks(conn: psycopg.Connection) -> None:
    root = Path(__file__).resolve().parents[1]
    for manifest in sorted((root / "task_payloads").glob("*/task.json")):
        directory = manifest.parent
        key = directory.name
        if conn.execute("SELECT 1 FROM sys_task_definition WHERE key = %s", (key,)).fetchone():
            continue

        spec = json.loads(manifest.read_text(encoding="utf-8"))
        definition = TaskDefinition.model_validate({"key": key, **spec})
        files = {
            path.relative_to(directory).as_posix(): path.read_bytes()
            for path in directory.rglob("*")
            if path.is_file() and "__pycache__" not in path.parts
        }
        for name in spec.get("shared_files", []):
            files[name] = (root / name).read_bytes()
        buffer = BytesIO()
        with ZipFile(buffer, "w", compression=ZIP_DEFLATED) as archive:
            for name, data in sorted(files.items()):
                archive.writestr(name, data)
        conn.execute(
            """
            INSERT INTO sys_task_definition (key, name, description, type, entrypoint, payload)
            VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT (key) DO NOTHING
            """,
            (
                key, definition.name, definition.description, definition.type,
                Jsonb(definition.entrypoint) if definition.entrypoint is not None else None,
                buffer.getvalue(),
            ),
        )
