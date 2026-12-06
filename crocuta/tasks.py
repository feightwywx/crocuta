import json
from datetime import datetime
from io import BytesIO
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID, uuid4
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile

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
        old_entrypoint = conn.execute("""
            SELECT data_type FROM information_schema.columns
            WHERE table_schema = current_schema() AND table_name = 'sys_task_definition'
                AND column_name = 'entrypoint'
            """).fetchone()
        if old_entrypoint and old_entrypoint[0] == "text":
            conn.execute("""
                ALTER TABLE sys_task_definition ALTER COLUMN entrypoint TYPE jsonb USING
                    CASE
                        WHEN entrypoint IS NULL THEN NULL
                        WHEN entrypoint LIKE '%.py' THEN
                            jsonb_build_array('python', '-m', replace(left(entrypoint, -3), '/', '.'))
                        ELSE jsonb_build_array(entrypoint)
                    END
                """)
        conn.execute("""
            ALTER TABLE sys_task_definition
                ADD COLUMN IF NOT EXISTS payload bytea,
                ADD COLUMN IF NOT EXISTS type text CHECK (type IN ('dockerfile', 'command')),
                ADD COLUMN IF NOT EXISTS entrypoint jsonb,
                DROP COLUMN IF EXISTS dockerfile,
                DROP COLUMN IF EXISTS build_target,
                DROP COLUMN IF EXISTS handler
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
        has_id = conn.execute("""
            SELECT 1 FROM information_schema.columns
            WHERE table_schema = current_schema() AND table_name = 'sys_task_definition' AND column_name = 'id'
            """).fetchone()
        if not has_id:
            conn.execute("""
                ALTER TABLE sys_task_run
                    DROP CONSTRAINT IF EXISTS task_runs_task_key_fkey,
                    DROP CONSTRAINT IF EXISTS sys_task_run_task_key_fkey
                """)
            conn.execute("""
                ALTER TABLE sys_task_definition
                    ADD COLUMN id uuid DEFAULT gen_random_uuid(),
                    ALTER COLUMN key SET NOT NULL,
                    ADD CONSTRAINT sys_task_definition_key_key UNIQUE (key),
                    DROP CONSTRAINT IF EXISTS task_definitions_pkey,
                    DROP CONSTRAINT IF EXISTS sys_task_definition_pkey,
                    ADD CONSTRAINT sys_task_definition_pkey PRIMARY KEY (id)
                """)
            conn.execute("""
                ALTER TABLE sys_task_run ADD CONSTRAINT sys_task_run_task_key_fkey
                    FOREIGN KEY (task_key) REFERENCES sys_task_definition (key)
                """)
        old_status_check = conn.execute("""
            SELECT 1 FROM pg_constraint
            WHERE conrelid = 'sys_task_run'::regclass AND conname = 'task_runs_status_check'
            """).fetchone()
        if old_status_check:
            conn.execute("""
                ALTER TABLE sys_task_run DROP CONSTRAINT task_runs_status_check,
                ADD CONSTRAINT sys_task_run_state_check
                    CHECK (status IN ('queued', 'running', 'succeeded', 'failed'))
                """)
        conn.execute("DROP INDEX IF EXISTS one_active_run_per_task")
        conn.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS one_inflight_run_per_task
            ON sys_task_run (task_key) WHERE status IN ('queued', 'running')
            """)
        seed_tasks(conn)
        conn.execute("""
            UPDATE sys_task_definition SET entrypoint = NULL
            WHERE type = 'dockerfile' AND entrypoint IS NOT NULL
            """)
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


def _migrate_blog_payload(payload: bytes, directory: Path, root: Path, shared_files: list[str]) -> bytes:
    script_path = "crocuta/build_blog.py"
    old_route = b'''cards_url = f"{api_url.rstrip('/')}/blog"'''
    new_route = b'''cards_url = f"{api_url.rstrip('/')}/api/blog"'''
    try:
        with ZipFile(BytesIO(payload)) as previous:
            script = previous.read(script_path)
            names = set(previous.namelist())
            if (b'c23bcbfad5f1307cb32874fab723a2078220ae97' in script
                    and b'shutil.copytree(site / ".next"' in script):
                replacements = {name: (root / name).read_bytes() for name in shared_files}
                replacements[script_path] = (directory / script_path).read_bytes()
            elif b"def export_content(" in script:
                replacements = {name: (root / name).read_bytes() for name in shared_files if name not in names}
            else:
                migrated = script.replace(old_route, new_route)
                migrated = migrated.replace(
                    b"from urllib.request import urlopen",
                    b"from urllib.request import Request, urlopen",
                )
                migrated = migrated.replace(
                    b"with urlopen(cards_url, timeout=30) as response:",
                    b"""with urlopen(Request(cards_url, headers={"Authorization": "Bearer " + os.environ["CROCUTA_API_TOKEN"]}), timeout=30) as response:""",
                )
                replacements = {script_path: migrated} if migrated != script else {}
            if not replacements:
                return payload

            buffer = BytesIO()
            with ZipFile(buffer, "w") as updated:
                updated.comment = previous.comment
                for member in previous.infolist():
                    updated.writestr(member, replacements.pop(member.filename, previous.read(member)))
                for name, data in replacements.items():
                    updated.writestr(name, data)
            return buffer.getvalue()
    except (BadZipFile, KeyError):
        return payload


def seed_tasks(conn: psycopg.Connection) -> None:
    root = Path(__file__).resolve().parents[1]
    for manifest in sorted((root / "task_payloads").glob("*/task.json")):
        directory = manifest.parent
        key = directory.name
        spec = json.loads(manifest.read_text(encoding="utf-8"))
        definition = TaskDefinition.model_validate({"key": key, **spec})
        row = conn.execute(
            "SELECT payload, type, entrypoint FROM sys_task_definition WHERE key = %s FOR UPDATE", (key,)
        ).fetchone()
        payload = row[0] if row else None
        legacy_files = {}
        if payload and (row[1] or definition.type) == "dockerfile" and (row[1] is None or row[2] is not None):
            with ZipFile(BytesIO(payload)) as previous:
                has_recipe = "Dockerfile" in previous.namelist()
                seed_recipe = (directory / "Dockerfile").read_bytes()
                # One demo version stored the launch command only in the database.
                previous_seed = [line for line in seed_recipe.splitlines() if not line.startswith(b"ENTRYPOINT ")]
                restore_recipe = has_recipe and previous.read("Dockerfile").splitlines() == previous_seed
                if (row[1] is None and not has_recipe) or restore_recipe:
                    legacy_files = {
                        member.filename: previous.read(member)
                        for member in previous.infolist() if not member.is_dir()
                    }
                    if restore_recipe:
                        legacy_files["Dockerfile"] = seed_recipe
                    payload = None
        if not payload:
            files = {
                path.relative_to(directory).as_posix(): path.read_bytes()
                for path in directory.rglob("*")
                if path.is_file() and "__pycache__" not in path.parts
            }
            for name in spec.get("shared_files", []):
                files[name] = (root / name).read_bytes()
            files.update(legacy_files)
            buffer = BytesIO()
            with ZipFile(buffer, "w", compression=ZIP_DEFLATED) as archive:
                for name, data in sorted(files.items()):
                    archive.writestr(name, data)
            payload = buffer.getvalue()
        if key == "blog-build" and row and row[0] and row[1] in (None, "dockerfile"):
            # Existing demos execute the ZIP stored in PostgreSQL.
            payload = _migrate_blog_payload(payload, directory, root, spec.get("shared_files", []))
        conn.execute(
            """
            INSERT INTO sys_task_definition (key, name, description, type, entrypoint, payload)
            VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT (key) DO UPDATE SET
                type = COALESCE(sys_task_definition.type, EXCLUDED.type),
                entrypoint = COALESCE(sys_task_definition.entrypoint, EXCLUDED.entrypoint),
                payload = EXCLUDED.payload
            WHERE sys_task_definition.type IS NULL
                OR (sys_task_definition.entrypoint IS NULL AND EXCLUDED.entrypoint IS NOT NULL)
                OR sys_task_definition.payload IS DISTINCT FROM EXCLUDED.payload
            """,
            (
                key, definition.name, definition.description, definition.type,
                Jsonb(definition.entrypoint) if definition.entrypoint is not None else None,
                payload,
            ),
        )
