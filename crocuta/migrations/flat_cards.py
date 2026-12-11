"""Rename legacy tables and convert legacy card data into typed columns.

The API runs this migration at startup. To run it separately, stop the API and task runner:
    python -m crocuta.migrations.flat_cards
"""
import os

import psycopg
from psycopg import sql

from ..modules.blog.cards import parse_blog_timestamp


TABLE_RENAMES = {
    "third_party_apps": "sys_app_registry",
    "sys_third_party_app": "sys_app_registry",
    "app_permissions": "sys_app_permission",
    "task_definitions": "sys_task_definition",
    "task_runs": "sys_task_run",
    "blog_cards": "blog_article",
    "blog_comments": "blog_comment",
}


def rename_tables(conn: psycopg.Connection) -> None:
    schema, = conn.execute("SELECT current_schema()").fetchone()
    relations = {name for (name,) in conn.execute("""
        SELECT c.relname FROM pg_class AS c
        JOIN pg_namespace AS n ON n.oid = c.relnamespace
        WHERE n.nspname = %s AND c.relname = ANY (%s::name[])
    """, (schema, [*TABLE_RENAMES, *TABLE_RENAMES.values()]))}
    for old, new in TABLE_RENAMES.items():
        if old not in relations:
            continue
        if new in relations:
            raise RuntimeError(f"Cannot rename {schema}.{old}: {schema}.{new} already exists.")
        conn.execute(sql.SQL("ALTER TABLE {} RENAME TO {}").format(
            sql.Identifier(schema, old), sql.Identifier(new),
        ))
        relations.add(new)


def migrate_article_timestamps(conn: psycopg.Connection) -> None:
    columns = conn.execute("""
        SELECT column_name, data_type FROM information_schema.columns
        WHERE table_schema = current_schema()
          AND table_name = 'blog_article'
          AND column_name IN ('created', 'modified')
          AND data_type IN ('text', 'timestamp without time zone')
    """).fetchall()
    for name, data_type in columns:
        column = sql.Identifier(name)
        if data_type == "text":
            rows = conn.execute(sql.SQL("""
                SELECT id, {} FROM blog_article WHERE {} IS NOT NULL
            """).format(column, column)).fetchall()
            updates = [(parse_blog_timestamp(value).isoformat(), record_id) for record_id, value in rows]
            with conn.cursor() as cursor:
                cursor.executemany(sql.SQL("""
                    UPDATE blog_article SET {} = %s WHERE id = %s
                """).format(column), updates)
            conversion = sql.SQL("{}::timestamptz").format(column)
        else:
            conversion = sql.SQL("{} AT TIME ZONE INTERVAL '+08:00'").format(column)
        conn.execute(sql.SQL("""
            ALTER TABLE blog_article ALTER COLUMN {} TYPE timestamptz USING {}
        """).format(column, conversion))


def migrate_comment_columns(conn: psycopg.Connection) -> None:
    columns = {name for (name,) in conn.execute("""
        SELECT column_name FROM information_schema.columns
        WHERE table_schema = current_schema() AND table_name = 'blog_comment'
    """)}
    if "created_at" in columns:
        conn.execute("ALTER TABLE blog_comment RENAME COLUMN created_at TO created")
    if columns:
        additions = [
            sql.SQL("ADD COLUMN {} {}").format(sql.Identifier(name), sql.SQL(kind))
            for name, kind in (("modified", "timestamptz"), ("ua", "text"), ("ip", "inet"))
            if name not in columns
        ]
        if additions:
            conn.execute(sql.SQL("ALTER TABLE blog_comment {}").format(sql.SQL(", ").join(additions)))


def migrate(conn: psycopg.Connection) -> None:
    conn.execute("SELECT pg_advisory_xact_lock(hashtext('crocuta.storage'), hashtext(current_schema()))")
    rename_tables(conn)
    legacy_columns = conn.execute("""
        SELECT table_name, column_name FROM information_schema.columns
        WHERE table_schema = current_schema()
          AND (table_name, column_name) IN (
              ('sys_app_registry', 'data'), ('sys_app_permission', 'data'),
              ('blog_article', 'post')
          )
    """).fetchall()
    legacy = set(legacy_columns)

    if ("sys_app_registry", "data") in legacy:
        conn.execute("""
            ALTER TABLE sys_app_registry
                ADD COLUMN name text,
                ADD COLUMN enabled boolean,
                ADD COLUMN credential_hash text;
            UPDATE sys_app_registry SET
                name = data->>'name',
                enabled = (data->>'enabled')::boolean,
                credential_hash = data->>'credential_hash';
            ALTER TABLE sys_app_registry
                ALTER COLUMN name SET NOT NULL,
                ALTER COLUMN enabled SET NOT NULL,
                ALTER COLUMN credential_hash SET NOT NULL,
                DROP COLUMN data,
                DROP COLUMN key;
        """)
    if ("sys_app_permission", "data") in legacy:
        conn.execute("""
            ALTER TABLE sys_app_permission
                ADD COLUMN app_id uuid,
                ADD COLUMN module_id text,
                ADD COLUMN kind text,
                ADD COLUMN resource text,
                ADD COLUMN action text;
            UPDATE sys_app_permission SET
                app_id = (data->>'app_id')::uuid,
                module_id = data->>'module_id',
                kind = data->>'kind',
                resource = data->>'resource',
                action = data->>'action';
            ALTER TABLE sys_app_permission
                ALTER COLUMN app_id SET NOT NULL,
                ALTER COLUMN module_id SET NOT NULL,
                ALTER COLUMN kind SET NOT NULL,
                ALTER COLUMN resource SET NOT NULL,
                ALTER COLUMN action SET NOT NULL,
                DROP COLUMN data,
                DROP COLUMN key,
                ADD CONSTRAINT sys_app_permission_grant_unique
                    UNIQUE (app_id, module_id, kind, resource, action);
        """)
    if ("blog_article", "post") in legacy:
        conn.execute("""
            ALTER TABLE blog_article
                ADD COLUMN title text,
                ADD COLUMN category text,
                ADD COLUMN created text,
                ADD COLUMN modified text,
                ADD COLUMN tags text[],
                ADD COLUMN cover text,
                ADD COLUMN content text;
            UPDATE blog_article SET
                title = post->>'title',
                category = post->>'category',
                created = post->>'created',
                modified = post->>'modified',
                tags = ARRAY(SELECT jsonb_array_elements_text(post->'tags')),
                cover = post->>'cover',
                content = post->>'content';
            ALTER TABLE blog_article
                ALTER COLUMN title SET NOT NULL,
                ALTER COLUMN category SET NOT NULL,
                ALTER COLUMN created SET NOT NULL,
                ALTER COLUMN tags SET NOT NULL,
                ALTER COLUMN content SET NOT NULL,
                DROP COLUMN post;
        """)
    conn.execute("""
        ALTER TABLE IF EXISTS blog_article
            DROP COLUMN IF EXISTS source_sha256,
            ADD COLUMN IF NOT EXISTS cover text,
            ADD COLUMN IF NOT EXISTS asset_ids uuid[] NOT NULL DEFAULT '{}'::uuid[]
    """)
    migrate_article_timestamps(conn)
    migrate_comment_columns(conn)


if __name__ == "__main__":
    with psycopg.connect(os.environ["DATABASE_URL"]) as connection:
        migrate(connection)
    print("Storage migration completed.")
