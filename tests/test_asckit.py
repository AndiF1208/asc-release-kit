import io
import os
import struct
import tempfile
import unittest
import zlib
from contextlib import redirect_stdout
from unittest import mock

from asckit import __main__ as cli
from asckit import client, screenshots, submit


def make_png(path, width, height, alpha=False):
    """Write a solid-colour PNG; colour type 6 has alpha, 2 does not."""
    colour = 6 if alpha else 2
    px = b"\x20\x40\x80\xff" if alpha else b"\x20\x40\x80"
    raw = b"".join(b"\x00" + px * width for _ in range(height))

    def chunk(tag, payload):
        return (struct.pack(">I", len(payload)) + tag + payload
                + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF))

    with open(path, "wb") as f:
        f.write(screenshots.PNG_SIGNATURE
                + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, colour, 0, 0, 0))
                + chunk(b"IDAT", zlib.compress(raw))
                + chunk(b"IEND", b""))


class ScreenshotCheckTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.dir.cleanup()

    def png(self, name, w, h, alpha=False):
        path = os.path.join(self.dir.name, name)
        make_png(path, w, h, alpha)
        return path

    def test_accepted_size_without_alpha_passes(self):
        self.assertEqual(screenshots.check(self.png("ok.png", 1242, 2208)), [])

    def test_landscape_mac_size_passes(self):
        self.assertEqual(screenshots.check(self.png("mac.png", 1280, 800)), [])

    def test_wrong_size_is_reported(self):
        problems = screenshots.check(self.png("odd.png", 1000, 1000))
        self.assertEqual(len(problems), 1)
        self.assertIn("1000x1000", problems[0])

    def test_alpha_channel_is_reported(self):
        problems = screenshots.check(self.png("alpha.png", 1242, 2208, alpha=True))
        self.assertTrue(any("alpha" in p for p in problems))

    def test_non_png_is_reported(self):
        path = os.path.join(self.dir.name, "x.png")
        with open(path, "wb") as f:
            f.write(b"not an image")
        self.assertEqual(screenshots.check(path), ["not a PNG file"])

    def test_upload_refuses_bad_file_before_any_request(self):
        path = self.png("odd.png", 10, 10)
        with mock.patch.object(client, "request") as req:
            with self.assertRaises(SystemExit):
                screenshots.upload("iap", "123", path)
            req.assert_not_called()


class ClassifyTest(unittest.TestCase):
    def test_states(self):
        self.assertEqual(submit.classify("READY_TO_SUBMIT"), "ready")
        self.assertEqual(submit.classify("REJECTED"), "ready")
        self.assertEqual(submit.classify("READY_FOR_SALE"), "done")
        self.assertEqual(submit.classify("REMOVED_FROM_SALE"), "done")
        self.assertEqual(submit.classify("MISSING_METADATA"), "blocking")
        self.assertEqual(submit.classify(None), "blocking")


def fake_get_all(url, params=None):
    pages = {
        "/apps/1/inAppPurchasesV2": [
            {"id": "i1", "attributes": {"productId": "pro", "state": "READY_TO_SUBMIT"}},
            {"id": "i2", "attributes": {"productId": "old", "state": "READY_FOR_SALE"}},
            {"id": "i3", "attributes": {"productId": "tips", "state": "MISSING_METADATA"}},
        ],
        "/reviewSubmissions": [],
        "/apps/1/subscriptionGroups": [{"id": "g1", "attributes": {}}],
        "/subscriptionGroups/g1/subscriptions": [
            {"id": "s1", "attributes": {"productId": "monthly", "state": "REJECTED"}},
        ],
    }
    return {"data": pages[url], "included": []}


class AuditTest(unittest.TestCase):
    def test_audit_sorts_products(self):
        with mock.patch.object(client, "get_all", side_effect=fake_get_all):
            ready, blocking, groups = submit.audit_products("1")
        self.assertEqual(ready, [("iap", "i1", "pro", None), ("sub", "s1", "monthly", None)])
        self.assertEqual(groups, ["g1"])
        self.assertEqual(blocking, [("iap", "i3", "tips", "MISSING_METADATA")])

    def test_submit_aborts_on_blocking_product_without_writing(self):
        version = {"id": "v1", "attributes": {
            "versionString": "1.0", "platform": "IOS", "appStoreState": "PREPARE_FOR_SUBMISSION"}}
        with mock.patch.object(client, "get_all", side_effect=fake_get_all), \
                mock.patch.object(submit, "select_version", return_value=version), \
                mock.patch.object(submit, "check_release_type"), \
                mock.patch.object(submit, "find_build",
                                  return_value={"id": "b1", "attributes": {"version": "7"}}), \
                mock.patch.object(client, "request") as req, \
                redirect_stdout(io.StringIO()) as out:
            code = submit.run("1", "MANUAL")
        self.assertEqual(code, 2)
        self.assertIn("tips", out.getvalue())
        req.assert_not_called()


class CliTest(unittest.TestCase):
    def test_online_command_without_config_fails_cleanly(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(SystemExit) as ctx:
                cli.main(["status"])
        self.assertIn("ASC_KEY_PATH", str(ctx.exception))

    def test_cancel_without_yes_is_read_only(self):
        with mock.patch.object(client, "check_config"), \
                mock.patch.object(client, "request") as req, \
                redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli.main(["cancel", "abc"]), 0)
        req.assert_not_called()
        self.assertIn("--yes", out.getvalue())

    def test_redact_strips_tokens(self):
        text = client.redact("Authorization: Bearer abc.def.ghi and eyJa.eyJb.sig")
        self.assertNotIn("abc.def.ghi", text)
        self.assertNotIn("eyJa.eyJb.sig", text)

    def test_redact_strips_signed_url_query(self):
        text = client.redact("PUT https://upload.example.com/a/b?X-Sig=secret&e=1 failed")
        self.assertNotIn("secret", text)
        self.assertIn("https://upload.example.com/a/b", text)

    def test_foreign_absolute_url_is_refused_before_signing(self):
        with mock.patch.object(client, "headers") as hdr:
            for url in ("https://example.com/v1/apps",
                        "https://api.appstoreconnect.apple.com.example.com/v1/apps",
                        "http://api.appstoreconnect.apple.com/v1/apps"):
                with self.assertRaises(RuntimeError):
                    client.request("GET", url)
            hdr.assert_not_called()


class PngStructureTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "x.png")
        make_png(self.path, 1242, 2208)
        with open(self.path, "rb") as f:
            self.good = f.read()

    def tearDown(self):
        self.dir.cleanup()

    def write(self, data):
        with open(self.path, "wb") as f:
            f.write(data)

    def test_truncated_ihdr_is_a_problem_not_a_crash(self):
        self.write(self.good[:20])
        self.assertEqual(len(screenshots.check(self.path)), 1)

    def test_missing_image_data_is_reported(self):
        ihdr_end = 8 + 12 + 13
        iend = self.good[-12:]
        self.write(self.good[:ihdr_end] + iend)
        self.assertEqual(screenshots.check(self.path), ["PNG has no image data"])

    def test_missing_iend_is_reported(self):
        self.write(self.good[:-12])
        self.assertIn("IEND", screenshots.check(self.path)[0])

    def test_skip_check_still_refuses_malformed_png(self):
        self.write(self.good[:20])
        with mock.patch.object(client, "request") as req:
            with self.assertRaises(SystemExit):
                screenshots.upload("iap", "123", self.path, check_file=False)
            req.assert_not_called()


def complete(*_args, **_kwargs):
    return {"data": {"id": "x", "attributes": {"assetDeliveryState": {"state": "COMPLETE"}}}}


class UploadTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "ok.png")
        make_png(self.path, 1242, 2208)

    def tearDown(self):
        self.dir.cleanup()

    def test_upload_polls_the_new_asset(self):
        with mock.patch.object(screenshots.versions, "upload_legacy_screenshot",
                               return_value="new1"), \
                mock.patch.object(screenshots.time, "sleep"), \
                mock.patch.object(client, "get", side_effect=complete) as get, \
                redirect_stdout(io.StringIO()):
            self.assertEqual(screenshots.upload("iap", "p1", self.path), "new1")
        get.assert_called_with("/v1/inAppPurchaseAppStoreReviewScreenshots/new1")

    def test_pending_asset_is_not_reported_as_success(self):
        pending = {"data": {"attributes": {"assetDeliveryState": {"state": "UPLOAD_COMPLETE"}}}}
        with mock.patch.object(screenshots.versions, "upload_legacy_screenshot",
                               return_value="new1"), \
                mock.patch.object(screenshots.time, "sleep"), \
                mock.patch.object(client, "get", return_value=pending), \
                redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit) as ctx:
                screenshots.upload("iap", "p1", self.path)
        self.assertIn("new1", str(ctx.exception))

    def test_subscription_uses_review_screenshot_resource(self):
        def request(method, url, body=None, params=None):
            if method == "GET":
                return 404, "not found"
            if method == "POST":
                return 201, {"data": {"id": "shot1", "attributes": {"uploadOperations": []}}}
            return 200, {"data": {"id": "shot1"}}

        with mock.patch.object(client, "request", side_effect=request) as req, \
                mock.patch.object(screenshots.time, "sleep"), \
                mock.patch.object(client, "get", side_effect=complete) as get, \
                redirect_stdout(io.StringIO()):
            self.assertEqual(screenshots.upload("sub", "s1", self.path), "shot1")
        urls = [c.args[1] for c in req.call_args_list]
        self.assertIn("/v1/subscriptionAppStoreReviewScreenshots", urls)
        self.assertFalse(any("subscriptionImages" in u for u in urls))
        get.assert_called_with("/v1/subscriptionAppStoreReviewScreenshots/shot1")

    def test_failed_delete_stops_before_upload(self):
        def request(method, url, body=None, params=None):
            if method == "GET":
                return 200, {"data": {"id": "old1"}}
            return 500, "server error"

        with mock.patch.object(client, "request", side_effect=request) as req, \
                redirect_stdout(io.StringIO()), mock.patch.object(client, "warn"):
            with self.assertRaises(SystemExit):
                screenshots.versions.delete_existing("sub", "s1")
        self.assertNotIn("POST", [c.args[0] for c in req.call_args_list])


class SubmitWriteTest(unittest.TestCase):
    def test_failed_group_attach_stops_before_submit(self):
        products = [("group", None, "g1", "gv1")]
        with mock.patch.object(client, "request",
                               return_value=(201, {"data": {"id": "item1"}})) as req, \
                mock.patch.object(submit.versions, "attach_version_item",
                                  return_value=(409, "conflict")), \
                mock.patch.object(client, "get_all",
                                  return_value={"data": [{"id": "item1"}]}), \
                redirect_stdout(io.StringIO()) as out:
            code = submit._fill_and_submit("sub1", "v1", products, "MANUAL", None)
        self.assertEqual(code, 3)
        self.assertNotIn("PATCH", [c.args[0] for c in req.call_args_list])
        self.assertIn("sub1", out.getvalue())

    def test_failed_cancel_stops(self):
        with mock.patch.object(client, "request", return_value=(409, "conflict")):
            with self.assertRaises(SystemExit):
                submit.cancel_and_wait("s1")

    def test_only_submissions_of_this_version_are_stuck(self):
        def linked(vid):
            return {"appStoreVersionForReview": {"data": {"id": vid} if vid else None}}
        data = {"data": [{"id": "a", "relationships": linked("v1")},
                         {"id": "b", "relationships": linked("v2")},
                         {"id": "c", "relationships": linked(None)}]}
        with mock.patch.object(client, "get", return_value=data):
            self.assertEqual(submit.stuck_submissions("1", "IOS", "v1"), ["a"])

    def test_release_date_compares_instants(self):
        data = {"data": {"attributes": {"releaseType": "SCHEDULED",
                                        "earliestReleaseDate": "2026-12-01T09:00:00+00:00"}}}
        with mock.patch.object(client, "get", return_value=data):
            submit.check_release_type("v1", "SCHEDULED", "2026-12-01T09:00:00Z")
            with self.assertRaises(SystemExit):
                submit.check_release_type("v1", "SCHEDULED", "2026-12-01T10:00:00Z")


class ResubmitTest(unittest.TestCase):
    """submit.run() while a rejected submission "old" still holds the version."""

    def resubmit(self, before, after, dry_run=False, held=("iv1", "ACCEPTED"),
                 cancels=True, subscription=False):
        """The product changes state once "old" is cancelled.

        held is the product version in "old" and the state of its item.
        """
        self.writes, cancelled = [], []
        relationship = "subscriptionVersion" if subscription else "inAppPurchaseVersion"
        product_version = "sv1" if subscription else "iv1"

        def get_all(url, params=None):
            if url == "/reviewSubmissions":
                stuck = params["filter[state]"] == "UNRESOLVED_ISSUES"
                return {"data": [{"id": "old", "relationships": {"appStoreVersionForReview": {
                    "data": {"id": "v1"}}}}] if stuck else []}
            if url == "/reviewSubmissions/old/items":
                self.assertIn(relationship, params["include"].split(","))
                return {"data": [
                    {"id": "o1", "attributes": {"state": "REJECTED"}, "relationships": {}},
                    {"id": "o2", "attributes": {"state": held[1]}, "relationships": {
                        relationship: {"data": {"id": held[0]}}}}]}
            product = {"id": "s1" if subscription else "i1", "attributes": {
                "productId": "pro", "state": after if cancelled else before}}
            return {"data": {
                "/apps/1/inAppPurchasesV2": [] if subscription else [product],
                "/apps/1/subscriptionGroups": [{"id": "g1", "attributes": {}}],
                "/subscriptionGroups/g1/subscriptions": [product] if subscription else [],
                "/reviewSubmissions/new/items": [
                    {"id": f"item-{v}", "attributes": {"state": "READY_FOR_REVIEW"}}
                    for v in self.items()],
            }[url]}

        def request(method, url, body=None, params=None):
            if method == "GET":
                if "Groups" in url:
                    self.assertTrue(cancelled, "group version read before the cancel")
                return 200, {"data": [{"id": "gv1" if "Groups" in url else product_version,
                                       "attributes": {"state": "REJECTED"}}]}
            self.writes.append((method, url, body))
            new_id = f"item-{self.items()[-1]}" if url.endswith("Items") else "new"
            return 200, {"data": {"id": new_id}}

        version = {"id": "v1", "attributes": {
            "versionString": "1.0", "platform": "IOS", "appStoreState": "REJECTED"}}
        with mock.patch.object(client, "get_all", side_effect=get_all), \
                mock.patch.object(client, "request", side_effect=request), \
                mock.patch.object(submit, "select_version", return_value=version), \
                mock.patch.object(submit, "check_release_type"), \
                mock.patch.object(submit, "find_build",
                                  return_value={"id": "b1", "attributes": {"version": "7"}}), \
                mock.patch.object(submit, "cancel_and_wait", side_effect=cancelled.append), \
                redirect_stdout(io.StringIO()) as out:
            code = submit.run("1", "MANUAL", dry_run=dry_run)
        self.assertEqual(cancelled, ["old"] if cancels and not dry_run else [])
        return code, out.getvalue()

    def items(self):
        """IDs of the versions added to the new submission."""
        return [rel["data"]["id"] for _, url, body in self.writes if url.endswith("Items")
                for name, rel in body["data"]["relationships"].items()
                if name != "reviewSubmission"]

    def test_accepted_items_are_submitted_again(self):
        code, _ = self.resubmit("WAITING_FOR_REVIEW", "READY_TO_SUBMIT")
        self.assertEqual((code, self.items()), (0, ["v1", "iv1", "gv1"]))

    def test_pending_binary_approval_does_not_stop_a_resubmit(self):
        code, _ = self.resubmit("PENDING_BINARY_APPROVAL", "READY_TO_SUBMIT")
        self.assertEqual((code, self.items()), (0, ["v1", "iv1", "gv1"]))

    def test_pending_subscription_is_submitted_again(self):
        code, out = self.resubmit("PENDING_BINARY_APPROVAL", "READY_TO_SUBMIT",
                                  held=("sv1", "ACCEPTED"), subscription=True)
        self.assertEqual((code, self.items()), (0, ["v1", "sv1", "gv1"]))
        self.assertIn("submitted for review", out)

    def test_pending_product_outside_the_stuck_submission_stops_before_writing(self):
        for held in (("other", "ACCEPTED"), ("iv1", "REMOVED")):
            for dry_run in (False, True):
                with self.subTest(held=held, dry_run=dry_run):
                    code, out = self.resubmit("PENDING_BINARY_APPROVAL", "READY_TO_SUBMIT",
                                              dry_run=dry_run, held=held, cancels=False)
                    self.assertEqual((code, self.writes), (2, []))
                    self.assertIn("pro: PENDING_BINARY_APPROVAL", out)

    def test_product_blocking_after_cancel_stops_before_new_submission(self):
        code, out = self.resubmit("APPROVED", "MISSING_METADATA")
        self.assertEqual(code, 2)
        self.assertNotIn("/v1/reviewSubmissions", [url for _, url, _ in self.writes])
        self.assertIn("submission old was cancelled", out)

    def test_dry_run_promises_no_item_count_before_a_cancel(self):
        code, out = self.resubmit("APPROVED", "READY_TO_SUBMIT", dry_run=True)
        self.assertEqual((code, self.writes), (0, []))
        self.assertNotIn("item(s)", out)


if __name__ == "__main__":
    unittest.main()
