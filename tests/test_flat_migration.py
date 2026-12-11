"""Run only against an explicitly configured isolated PostgreSQL database."""
import json
import os
import unittest
from uuid import uuid4

import psycopg
from psycopg import sql

from crocuta.migrations.flat_cards import migrate
from crocuta.modules.blog.cards import parse_blog_timestamp


TABLES = {
    "blog_article": ("blog_cards",),
    "blog_comment": ("blog_comments",),
    "sys_app_registry": ("sys_third_party_app", "third_party_apps"),
    "sys_app_permission": ("app_permissions",),
    "sys_task_definition": ("task_definitions",),
    "sys_task_run": ("task_runs",),
}


def table_names(conn):
    return {name for (name,) in conn.execute("""
        SELECT tablename FROM pg_tables WHERE schemaname = current_schema()
    """)}


def snapshot(conn):
    names = table_names(conn)
    result = {}
    for table, old_tables in TABLES.items():
        source = next((name for name in (table, *old_tables) if name in names), None)
        if source is None and table == "blog_comment":
            continue
        rows = conn.execute(sql.SQL(
            "SELECT to_jsonb(record) FROM {} record ORDER BY id"
        ).format(sql.Identifier(source))).fetchall()
        records = []
        for (row,) in rows:
            if table == "blog_article":
                if "post" in row:
                    row.update(row.pop("post"))
                row.pop("source_sha256", None)
                row.setdefault("cover", None)
                row.setdefault("asset_ids", [])
            if table == "blog_comment" and "created_at" in row:
                row["created"] = row.pop("created_at")
            if table == "blog_comment":
                row.setdefault("ua", None)
                row.setdefault("ip", None)
            if table in ("blog_article", "blog_comment"):
                row.setdefault("modified", None)
                for name in ("created", "modified"):
                    if row[name] is not None:
                        row[name] = parse_blog_timestamp(row[name]).isoformat()
            if table in ("sys_app_registry", "sys_app_permission"):
                row.pop("key", None)
                if "data" in row:
                    row.update(row.pop("data"))
            records.append(row)
        result[table] = records
    return json.dumps(result, sort_keys=True)


@unittest.skipUnless(os.environ.get("CROCUTA_TEST_DATABASE_URL"), "Set an isolated test database.")
class FlatMigrationTest(unittest.TestCase):
    def test_removes_only_article_hash(self):
        with psycopg.connect(os.environ["CROCUTA_TEST_DATABASE_URL"]) as conn, conn.transaction(force_rollback=True):
            schema = sql.Identifier("article_" + uuid4().hex)
            conn.execute(sql.SQL("CREATE SCHEMA {}").format(schema))
            conn.execute(sql.SQL("SET LOCAL search_path TO {}").format(schema))
            conn.execute("""
                CREATE TABLE blog_article (
                    id uuid PRIMARY KEY, slug text UNIQUE, source_sha256 text NOT NULL,
                    title text, content text, cover text, asset_ids uuid[] NOT NULL
                );
                INSERT INTO blog_article VALUES
                    (gen_random_uuid(), '71', repeat('a', 64), 'Title', 'Body', '/cover.jpg', ARRAY[gen_random_uuid()]);
            """)
            expected = conn.execute("SELECT to_jsonb(a) - 'source_sha256' FROM blog_article a").fetchone()
            for _ in range(2):
                migrate(conn)
                self.assertEqual(conn.execute("SELECT to_jsonb(a) FROM blog_article a").fetchone(), expected)

    def test_migration_preserves_records_and_is_repeatable(self):
        with psycopg.connect(os.environ["CROCUTA_TEST_DATABASE_URL"]) as conn:
            conn.execute("SET LOCAL TIME ZONE 'America/New_York'")
            before = snapshot(conn)
            migrate(conn)
            self.assertEqual(before, snapshot(conn))
            names = table_names(conn)
            self.assertTrue(json.loads(before).keys() <= names)
            self.assertTrue(names.isdisjoint(old for aliases in TABLES.values() for old in aliases))
            migrate(conn)
            self.assertEqual(before, snapshot(conn))
            packed = conn.execute("""
                SELECT table_name, column_name FROM information_schema.columns
                WHERE table_schema = current_schema()
                  AND table_name IN ('sys_app_registry', 'sys_app_permission', 'blog_article')
                  AND column_name IN ('data', 'post', 'key', 'source_sha256')
            """).fetchall()
            self.assertEqual(packed, [])
            blog_timestamps = conn.execute("""
                SELECT table_name, column_name, data_type, is_nullable FROM information_schema.columns
                WHERE table_schema = current_schema() AND table_name IN ('blog_article', 'blog_comment')
                  AND column_name IN ('created', 'created_at', 'modified')
                ORDER BY table_name, column_name
            """).fetchall()
            self.assertEqual(blog_timestamps, [
                (table, field, "timestamp with time zone", nullable)
                for table in ("blog_article", "blog_comment") if table in names
                for field, nullable in (("created", "NO"), ("modified", "YES"))
            ])

            comment_metadata = conn.execute("""
                SELECT column_name, data_type, is_nullable FROM information_schema.columns
                WHERE table_schema = current_schema() AND table_name = 'blog_comment'
                  AND column_name IN ('ua', 'ip')
                ORDER BY column_name
            """).fetchall()
            self.assertEqual(comment_metadata, [
                ("ip", "inet", "YES"), ("ua", "text", "YES"),
            ] if "blog_comment" in names else [])


if __name__ == "__main__":
    unittest.main()
