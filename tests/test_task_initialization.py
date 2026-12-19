import os
import unittest
from io import BytesIO
from zipfile import ZipFile

import psycopg

from crocuta.tasks import TaskStore


@unittest.skipUnless(os.environ.get("CROCUTA_TEST_URL"), "Run inside the isolated test app.")
class TaskInitializationTest(unittest.TestCase):
    def test_restart_preserves_payload_and_queue(self):
        store = TaskStore(os.environ["DATABASE_URL"])
        with psycopg.connect(store.dsn) as conn, conn.transaction(force_rollback=True):
            conn.execute("CREATE SCHEMA task_init_test")
            conn.execute("SET LOCAL search_path TO task_init_test")
            store.initialize(conn)
            query = "SELECT payload FROM sys_task_definition WHERE key = 'blog-build'"
            with ZipFile(BytesIO(conn.execute(query).fetchone()[0])) as archive:
                self.assertIn("Dockerfile", archive.namelist())
                self.assertIn("crocuta/modules/drwf/photography/cards.py", archive.namelist())
                self.assertIn("crocuta/modules/drwf/blog/cards.py", archive.namelist())

            custom = BytesIO()
            with ZipFile(custom, "w") as archive:
                archive.writestr("Dockerfile", "FROM scratch")
            conn.execute("UPDATE sys_task_definition SET payload = %s WHERE key = 'blog-build'",
                         (custom.getvalue(),))
            conn.execute("""
                INSERT INTO sys_task_definition (key, name, description, type, entrypoint)
                VALUES ('other', 'Other', '', 'command', '["other"]');
                INSERT INTO sys_task_run (id, task_key, status) VALUES
                    (gen_random_uuid(), 'blog-build', 'queued'),
                    (gen_random_uuid(), 'other', 'running');
            """)
            store.initialize(conn)
            self.assertEqual(conn.execute(query).fetchone()[0], custom.getvalue())
            states = dict(conn.execute("SELECT task_key, status FROM sys_task_run"))
            self.assertEqual(states, {"blog-build": "queued", "other": "failed"})
