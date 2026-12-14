"""Validate Swagger contracts against an isolated Crocuta instance."""
import json
import os
import re
import unittest
from urllib.request import urlopen


@unittest.skipUnless(os.environ.get("CROCUTA_TEST_URL"), "Set an isolated CROCUTA_TEST_URL.")
class OpenAPIContractTest(unittest.TestCase):
    def test_parameters_and_models(self):
        with urlopen(os.environ["CROCUTA_TEST_URL"] + "/openapi.json", timeout=8) as response:
            spec = json.load(response)

        def resolve(schema):
            if "$ref" in schema:
                return spec["components"]["schemas"][schema["$ref"].split("/")[-1]]
            return schema

        paths = spec["paths"]
        for path, methods in paths.items():
            for method, operation in methods.items():
                with self.subTest(path=path, method=method):
                    parameters = operation.get("parameters", [])
                    self.assertFalse(any(p["name"] in ("args", "kwargs") for p in parameters))
                    for name in re.findall(r"{([^}]+)}", path):
                        parameter = next(p for p in parameters if p["name"] == name)
                        self.assertEqual(parameter["in"], "path")
                        self.assertTrue(parameter["required"])
                    for status, response in operation["responses"].items():
                        if status.startswith("2"):
                            for content in response.get("content", {}).values():
                                schema = resolve(content["schema"])
                                self.assertTrue(schema, "Missing response model")
                                if schema.get("type") == "array":
                                    self.assertTrue(resolve(schema["items"]))

        card = "/api/blog/cards/article"
        create = resolve(paths[card]["post"]["requestBody"]["content"]["application/json"]["schema"])
        self.assertIn("title", create["properties"])
        self.assertIn("title", create["required"])
        patch = resolve(paths[card + "/{record_id}"]["patch"]["requestBody"]["content"]["application/json"]["schema"])
        self.assertFalse(patch.get("required"))
        self.assertEqual(patch["properties"]["title"]["type"], "string")
        self.assertNotIn("default", patch["properties"]["title"])
        self.assertEqual(patch["properties"]["tags"]["items"]["type"], "string")
        result = resolve(paths[card]["post"]["responses"]["201"]["content"]["application/json"]["schema"])
        self.assertEqual(result["properties"]["id"]["format"], "uuid")
        self.assertIn("title", result["properties"])
        self.assertNotIn("data", result["properties"])
        for schema in (create, patch, result):
            self.assertNotIn("source_sha256", schema["properties"])
            self.assertEqual(schema["properties"]["is_publish"]["type"], "boolean")
            self.assertIn("preferred_style", schema["properties"])
            self.assertIn("password", schema["properties"])
        own = resolve(paths["/api/sys_permission/me"]["get"]["responses"]["200"]["content"]["application/json"]["schema"])
        grants = resolve(own["properties"]["permissions"]["items"])
        self.assertTrue({"id", "app_id", "module_id", "kind", "resource", "action"} <= grants["properties"].keys())
        catalog = paths["/api/sys_permission/resources"]["get"]
        resource = resolve(catalog["responses"]["200"]["content"]["application/json"]["schema"]["items"])
        self.assertTrue({"module_id", "requires", "endpoints", "grantable"} <= resource["properties"].keys())
        self.assertIn("description", catalog)
        exported = paths["/api/blog/{slug}/export"]["get"]["responses"]["200"]["content"]
        self.assertEqual(exported["text/markdown"]["schema"]["type"], "string")
        self.assertNotIn("application/json", exported)
        self.assertEqual(spec["security"], [{"ApplicationToken": []}])


if __name__ == "__main__":
    unittest.main()
