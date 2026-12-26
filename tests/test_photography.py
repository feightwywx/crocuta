import os
import unittest
from io import BytesIO
from uuid import uuid4

import test_permissions
from PIL import Image, TiffImagePlugin

from crocuta.modules.drwf.photography.jpeg import decode


def jpeg(color="blue", metadata=False, equivalent=0):
    out = BytesIO()
    tags = Image.Exif()
    if metadata:
        tags[271] = "FUJIFILM"
        tags[272] = "X-S10"
        tags[315] = "private"
        tags[274] = 6
        tags[34665] = {
            36867: "2022:02:01 16:11:01", 33434: TiffImagePlugin.IFDRational(1, 170),
            34855: 160, 37386: 55, 41989: equivalent, 33437: 9, 42036: "XF18-55mm",
        }
    Image.new("RGB", (60, 40), color).save(out, "JPEG", exif=tags)
    return out.getvalue()


class PhotoTest(test_permissions.APITestCase):
    def test_exif(self):
        info = decode(jpeg(metadata=True)).metadata(uuid4())
        self.assertNotIn("private", info.model_dump_json())
        self.assertEqual(info.taken_at.isoformat(), "2022-02-01T16:11:01")
        self.assertEqual(info.exif.model_dump(), dict(
            camera="FUJIFILM X-S10", lens="XF18-55mm", focal_length_mm=55, focal_length_35mm=83, f_number=9,
            exposure_time="1/170", iso=160))
        self.assertEqual(decode(jpeg(metadata=True, equivalent=84)).exif.focal_length_35mm, 84)
        self.assertIsNone(decode(jpeg()).exif.focal_length_35mm)
        self.assertIsNone(decode(jpeg()).taken_at)

    @unittest.skipUnless(os.environ.get("CROCUTA_TEST_URL"), "Use an isolated API.")
    def test_routes(self):
        self.base = os.environ["CROCUTA_TEST_URL"]
        self.admin = os.environ["CROCUTA_ADMIN_TOKEN"]
        root = "/api/photography/photos"
        path = f"{root}/{uuid4()}"

        def application():
            return self.request("/api/sys_3rdapplist/apps", self.admin, "POST", {"name": str(uuid4())})

        def grant(app, resource, action="invoke"):
            kind = "http" if action == "invoke" else "card"
            self.grant(app, kind, resource, action, "photography")

        author, build = application(), application()
        w, r = author["credential"], build["credential"]

        def put(data, status, token=w, created=None):
            url = path if created is None else f"{path}?file_created_at={created}"
            return self.request(url, token, "PUT", data, status, raw=True, media_type="image/jpeg")

        data = jpeg(metadata=True)
        self.request(root, expected=401)
        put(data, 403)
        for resource in ("import_photo", "edit_photo", "get_photo"):
            grant(author, resource)
        grant(author, "photo", "create")
        put(data, 403)
        grant(author, "photo", "read")
        grant(author, "photo", "update")
        self.request(path, w, expected=404)
        self.request(path, w, "PATCH", {}, 404)
        put(b"not jpeg", 422)
        put(data[:100], 422)
        created = "2025-05-25T12:02:51"
        saved = put(data, 200, created=created)
        self.assertNotIn("data", saved)
        self.assertEqual(saved["taken_at"], "2022-02-01T16:11:01")
        self.assertEqual(saved["file_created_at"], created)
        patch = {"note": " hello ", "location": "here", "taken_at": "2020-01-01T10:20:30"}
        self.request(path, w, "PATCH", patch)
        edited = self.request(path, w, "PATCH", {"location": None})
        self.assertEqual(edited["note"], "hello")
        self.assertIsNone(edited["location"])
        self.assertEqual(put(data, 200), edited)
        put(jpeg("red"), 409)
        for change in ({"data": "x"}, {"taken_at": "2026-02-01T00:00:00Z"}):
            self.request(path, w, "PATCH", change, 422)
        self.assertEqual(self.request(path, w), edited)
        grant(build, "list_photos")
        grant(build, "read_photo_image")
        self.request(root, r, expected=403)
        grant(build, "photo", "read")
        self.assertIn(edited, self.request(root, r))
        self.assertEqual(self.request(path + "/image", r), data)
        self.request(root + f"/{uuid4()}/image", r, expected=404)
        put(data, 403, r)
        self.request("/api/photography/cards/photo", r, expected=404)
        path = f"{root}/{uuid4()}"
        fallback = put(jpeg(), 200, created=created)
        self.assertIsNone(fallback["taken_at"])
        self.assertEqual(fallback["file_created_at"], created)
        self.assertEqual(put(jpeg(), 200, created="2026-01-01T00:00:00"), fallback)
        listing = self.request(root, r)
        self.assertLess(listing.index(fallback), listing.index(edited))
        paths = self.request("/openapi.json")["paths"]
        route = root + "/{id}"
        self.assertIn("image/jpeg", paths[route]["put"]["requestBody"]["content"])
        response = paths[route + "/image"]["get"]["responses"]["200"]
        self.assertEqual(response["content"]["image/jpeg"]["schema"]["format"], "binary")
