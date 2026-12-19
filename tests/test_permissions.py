"""Integration tests against an isolated running Crocuta and its PostgreSQL.

Run inside its app container with CROCUTA_TEST_URL and CROCUTA_ADMIN_TOKEN.
"""
import asyncio
import json
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import uuid4

from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.shared._httpx_utils import create_mcp_http_client


class APITestCase(unittest.TestCase):
    def request(self, path, token=None, method="GET", body=None, expected=200, raw=False, media_type="text/markdown"):
        data = body
        headers = {}
        if token:
            headers["Authorization"] = "Bearer " + token
        if body is not None:
            if raw:
                headers["Content-Type"] = media_type
            else:
                data = json.dumps(body).encode()
                headers["Content-Type"] = "application/json"
        try:
            response = urlopen(Request(self.base + path, data, headers, method=method), timeout=8)
        except HTTPError as exc:
            response = exc
        with response:
            content = response.read()
            self.assertEqual(response.status, expected, (path, content))
            if content and response.headers.get_content_type() == "application/json":
                return json.loads(content)
            return content

    def grant(self, app, kind, resource, action="invoke", module="blog"):
        return self.request("/api/sys_permission/grants", self.admin, "POST", {
            "app_id": app["id"], "module_id": module,
            "kind": kind, "resource": resource, "action": action,
        })

    def revoke(self, grant):
        self.request("/api/sys_permission/grants/" + grant["id"], self.admin, "DELETE")


@unittest.skipUnless(os.environ.get("CROCUTA_TEST_URL"), "Set an isolated CROCUTA_TEST_URL.")
class PermissionsTest(APITestCase):
    def test_application_boundaries(self):
        self.base = os.environ["CROCUTA_TEST_URL"]
        self.admin = os.environ["CROCUTA_ADMIN_TOKEN"]
        self.reader = self.request("/api/sys_3rdapplist/apps", self.admin, "POST",
                                   {"name": "reader"})
        self.writer = self.request("/api/sys_3rdapplist/apps", self.admin, "POST",
                                   {"name": "writer"})
        r = self.reader["credential"]
        w = self.writer["credential"]
        self.request("/api/blog", expected=401)
        self.request("/mcp", expected=401)
        self.request("/tasks", expected=401)
        self.request("/_runner/claim", method="POST", expected=401)
        self.request("/api/blog", r, expected=403)
        self.request("/api/sys_permission/grants", r, expected=403)
        catalog = self.request("/api/sys_permission/resources", r)
        self.assertTrue(any(item["resource"] == "article" and item["kind"] == "card"
                            for item in catalog))
        self.assertTrue(all(not item["management"] for item in catalog))
        self.assertTrue(all("credential_hash" not in json.dumps(item) for item in catalog))
        get_post = next(item for item in catalog
                        if item["resource"] == "get_post" and item["kind"] == "http")
        self.assertEqual(get_post["endpoints"], [["GET", "/api/blog/{slug}"]])
        self.assertEqual(get_post["requires"][0]["resource"], "article")
        own = self.request("/api/sys_permission/me", r)
        self.assertEqual(own["app_id"], self.reader["id"])
        self.assertEqual(own["permissions"], [])
        self.request("/api/sys_permission/resources", expected=401)
        self.request("/api/sys_3rdapplist/apps", r, expected=403)
        self.request("/_runner/claim", r, "POST", expected=403)
        self.request("/api/sys_3rdapplist/cards/application", self.admin, expected=404)
        self.request("/api/sys_permission/cards/grant", self.admin, expected=404)

        article = ("---\ntitle: Permission fixture\ncategory: test\n"
                   "created: '2026-12-06'\ntags: []\n---\nBody.\n").encode()
        slug = "permission-" + uuid4().hex
        self.request(f"/api/blog/{slug}/import", w, "PUT", article, 403, raw=True)
        self.grant(self.writer, "http", "import_post")
        self.request(f"/api/blog/{slug}/import", w, "PUT", article, 403, raw=True)
        self.grant(self.writer, "card", "article", "create")
        imported = self.request(f"/api/blog/{slug}/import", w, "PUT", article, raw=True)
        self.assertEqual(imported["created"], "2026-12-05T16:00:00Z")
        self.assertIsNone(imported["modified"])
        comments_url = f"/api/blog/{slug}/comments"
        comment = self.request(comments_url, self.admin, "POST", {"body": "UTC fixture"}, 201)
        self.assertTrue(comment["created"].endswith("Z"))
        self.assertNotIn("created_at", comment)
        self.assertIsNone(comment["modified"])
        self.assertEqual(self.request(comments_url, self.admin), [comment])
        self.request(f"/api/blog/{slug}/import", w, "PUT", article, 403, raw=True)
        self.grant(self.writer, "card", "article", "read")
        same = article.replace(b"title: Permission fixture", b"title: 'Permission fixture'")
        self.assertEqual(self.request(f"/api/blog/{slug}/import", w, "PUT", same, raw=True), imported)
        self.request(f"/api/blog/{slug}/import", w, "PUT", article + b"Changed.", 409, raw=True)

        self.grant(self.reader, "http", "get_post")
        self.grant(self.reader, "http", "export_post")
        read_grant = self.grant(self.reader, "card", "article", "read")
        self.request(f"/api/blog/{slug}", r)
        exported = self.request(f"/api/blog/{slug}/export", r)
        self.assertIn(b"created: '2026-12-06 00:00:00'\n", exported)
        self.assertNotIn(b"\ncontent:", exported)
        self.assertNotIn(b"\nmodified:", exported)
        own = self.request("/api/sys_permission/me", r)
        self.assertTrue(all(item["app_id"] == self.reader["id"] for item in own["permissions"]))
        self.assertNotIn("data", own["permissions"][0])
        self.assertTrue(any(item["kind"] == "card" and item["action"] == "read"
                            for item in own["permissions"]))
        saved = self.request("/api/blog/cards/article", r)
        card = next(item for item in saved if item["slug"] == slug)
        card_url = "/api/blog/cards/article/" + card["id"]
        self.request(card_url, r)
        self.request(card_url, r, "PATCH", {"title": "denied"}, 403)
        self.request(card_url, r, "DELETE", expected=403)

        update_grant = self.grant(self.writer, "card", "article", "update")
        before = self.request(card_url, w)
        self.assertNotIn("source_sha256", before)
        self.request(card_url, w, "PATCH", {"source_sha256": "obsolete"}, 422)
        self.request(card_url, w, "PATCH", {"created": "invalid-date"}, 422)
        self.assertEqual(before, self.request(card_url, w))
        self.assertTrue(before["is_publish"])
        self.assertNotIn(b"is_publish:", exported)
        self.request(card_url, w, "PATCH", {"preferred_style": {"font": "invalid"}}, 422)
        self.assertNotIn(b"password:", exported)
        for invalid in ({"hint": "missing"}, {"pass": ""}, {"pass": 12}):
            self.request(card_url, w, "PATCH", {"password": invalid}, 422)
        password = {"pass": "0012", "hint": "四位数字"}
        settings = {"is_publish": False, "preferred_style": {"font": "serif"}, "password": password}
        self.request(card_url, w, "PATCH", settings)
        draft = self.request(f"/api/blog/{slug}/export", r)
        self.assertIn(b"is_publish: false", draft)
        self.assertIn(b"font: serif", draft)
        imported = self.request(f"/api/blog/{slug}/import", w, "PUT", draft, raw=True)
        self.assertEqual(imported["preferred_style"], settings["preferred_style"])
        self.assertEqual(imported["password"], password)
        self.request(card_url, w, "PATCH", {"password": {"pass": "new"}})
        self.request(f"/api/blog/{slug}/import", w, "PUT", draft, 409, raw=True)
        self.request(card_url, w, "PATCH", {"password": None})
        self.assertNotIn(b"password:", self.request(f"/api/blog/{slug}/export", r))
        dated = self.request(card_url, w, "PATCH", {"modified": "2026-12-06T01:23:45Z"})
        self.assertEqual(dated["modified"], "2026-12-06T01:23:45Z")
        self.request("/api/blog/" + slug, w, "PATCH", {"title": "Denied HTTP"}, 403)
        self.grant(self.writer, "http", "update_title")
        self.request("/api/blog/" + slug, w, "PATCH", {"title": "Authorized title"})
        self.request(f"/api/blog/{slug}/import", w, "PUT", article, 409, raw=True)
        self.assertEqual(self.request(card_url, w)["title"], "Authorized title")

        # A forged management grant still cannot turn a normal app into an administrator.
        self.grant(self.writer, "http", "grant_access", module="sys_permission")
        self.request("/api/sys_permission/grants", w, "POST", {
            "app_id": self.writer["id"], "module_id": "blog", "kind": "card",
            "resource": "article", "action": "delete",
        }, 403)

        async def mcp_cases():
            client = create_mcp_http_client(headers={"Authorization": "Bearer " + r})
            async with client:
                async with streamable_http_client(self.base + "/mcp", http_client=client) as (read, write):
                    async with ClientSession(read, write) as session:
                        await session.initialize()
                        self.assertEqual((await session.list_tools()).tools, [])
                        self.assertTrue((await session.call_tool(
                            "read_blog_post", {"slug": slug})).is_error)
                        tool_grant = self.grant(self.reader, "mcp", "read_blog_post")
                        self.assertEqual([tool.name for tool in (await session.list_tools()).tools],
                                         ["read_blog_post"])
                        self.assertFalse((await session.call_tool(
                            "read_blog_post", {"slug": slug})).is_error)
                        # Even on the same MCP session, each HTTP request has its own app.
                        client.headers["Authorization"] = "Bearer " + w
                        self.assertEqual((await session.list_tools()).tools, [])
                        self.assertTrue((await session.call_tool(
                            "read_blog_post", {"slug": slug})).is_error)
                        client.headers["Authorization"] = "Bearer " + r
                        self.revoke(read_grant)
                        self.assertTrue((await session.call_tool(
                            "read_blog_post", {"slug": slug})).is_error)
                        self.revoke(tool_grant)
                        self.assertEqual((await session.list_tools()).tools, [])
                        self.assertTrue((await session.call_tool(
                            "read_blog_post", {"slug": slug})).is_error)
        asyncio.run(mcp_cases())

        # Concurrent requests preserve the caller identity.
        self.grant(self.reader, "card", "article", "read")
        self.revoke(update_grant)
        tokens = [r, w] * 8
        def concurrent_read(token):
            self.request(card_url, token)
            self.request(card_url, token, "DELETE", expected=403)
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(concurrent_read, tokens))

        self.grant(self.writer, "card", "article", "delete")
        self.request(card_url, w, "DELETE")
        self.request(card_url, r, expected=404)
        # Standard create/update/delete use UUIDs and preserve validated card data.
        record = {name: value for name, value in before.items() if name != "id"}
        record["slug"] = "standard-" + uuid4().hex
        created = self.request("/api/blog/cards/article", w, "POST", record, 201)
        standard_url = "/api/blog/cards/article/" + created["id"]
        grant = self.grant(self.writer, "card", "article", "update")
        changed = self.request(standard_url, w, "PATCH", {"title": "Standard update"})
        self.assertEqual(changed["title"], "Standard update")
        self.request(standard_url, w, "DELETE")
        listed = self.request("/api/sys_3rdapplist/apps", self.admin)
        self.assertNotIn("credential", json.dumps(listed))
        self.assertNotIn("credential_hash", json.dumps(listed))
        self.request("/api/sys_3rdapplist/apps/" + self.reader["id"], self.admin,
                     "PATCH", {"enabled": False})
        self.request("/api/blog/cards/article", r, expected=401)
        self.request("/api/sys_3rdapplist/apps/" + self.reader["id"], self.admin,
                     "PATCH", {"enabled": True})
        reset = self.request("/api/sys_3rdapplist/apps/" + self.reader["id"] + "/credential",
                             self.admin, "POST")
        self.request("/api/blog/cards/article", r, expected=401)
        self.request("/api/blog/cards/article", reset["credential"])
        self.assertIn("ApplicationToken",
                      self.request("/openapi.json")["components"]["securitySchemes"])


if __name__ == "__main__":
    unittest.main()
