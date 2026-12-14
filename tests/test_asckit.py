import io
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

from asckit import __main__ as cli
from asckit import client, screenshots, submit


class ScreenshotCheckTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.dir.cleanup()

    def png(self, name, w, h, alpha=False):
        path = os.path.join(self.dir.name, name)
        screenshots.make_test_png(path, w, h, alpha)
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
        "/apps/1/subscriptionGroups": [{"id": "g1", "attributes": {}}],
        "/subscriptionGroups/g1/subscriptions": [
            {"id": "s1", "attributes": {"productId": "monthly", "state": "REJECTED"}},
        ],
    }
    return {"data": pages[url], "included": []}


class AuditTest(unittest.TestCase):
    def test_audit_sorts_products(self):
        with mock.patch.object(client, "get_all", side_effect=fake_get_all):
            out = submit.audit_products("1")
        self.assertEqual(out["ready_iaps"], [("i1", "pro")])
        self.assertEqual(out["ready_subs"], [("s1", "monthly")])
        self.assertEqual(out["group_ids"], ["g1"])
        self.assertEqual(out["blocking"], [("iap", "tips", "MISSING_METADATA")])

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


if __name__ == "__main__":
    unittest.main()
