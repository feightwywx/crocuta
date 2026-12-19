import unittest

from crocuta.modules.drwf.blog.article import BlogRecord, parse_markdown
from crocuta.modules.drwf.blog.sync import markdown_bytes, revision


class ArticlePasswordTest(unittest.TestCase):
    def test_sync_round_trip(self):
        def sync(data):
            post = parse_markdown(data)
            return markdown_bytes(BlogRecord(slug="test", **post.model_dump()))

        plain = sync(b"---\ntitle: Test\ncategory: test\ncreated: '2026-12-06'\ntags: []\n---\nBody")
        locked = sync(plain.replace(b"title:", b"password:\n  pass: '0012'\ntitle:"))
        self.assertEqual(sync(locked), locked)
        self.assertEqual(parse_markdown(locked).password.model_dump(exclude_none=True), {"pass": "0012"})
        self.assertNotEqual(revision(plain), revision(locked))
        changed = sync(locked.replace(b"0012", b"0013"))
        self.assertNotEqual(revision(changed), revision(locked))
        self.assertNotIn(b"password:", plain)
