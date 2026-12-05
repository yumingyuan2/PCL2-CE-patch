"""Regression tests for the shared CE/OE release planner."""

import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import call, patch
from urllib.error import HTTPError

from scripts import plan_releases as planner


PATH = "/repos/example/patch/releases/tags/v2.15.1-patched"
UPSTREAM_RELEASE = {
    "tag_name": "v2.15.1",
    "published_at": "2026-10-20T00:00:00Z",
    "prerelease": False,
}


def http_error(status, body=b"request failed"):
    return HTTPError(planner.API_ROOT + PATH, status, "error", {}, io.BytesIO(body))


class ReleasePlannerTests(unittest.TestCase):
    def setUp(self):
        urlopen = patch.object(planner.urllib.request, "urlopen")
        sleep = patch.object(planner.time, "sleep")
        self.urlopen = urlopen.start()
        self.sleep = sleep.start()
        self.addCleanup(urlopen.stop)
        self.addCleanup(sleep.stop)

    def test_planner_recovers_without_rebuilding_existing_assets(self):
        for edition, prefix in (("ce", "PCL2_CE"), ("oe", "PCL2_OE")):
            with self.subTest(edition=edition), tempfile.TemporaryDirectory() as tmp:
                output = Path(tmp) / "workflow-output"
                tag_suffix = "-oe-patched" if edition == "oe" else "-patched"
                assets = [
                    {"name": f"{prefix}_Release_{arch}_patched.exe"}
                    for arch in ("x64", "ARM64")
                ]
                self.urlopen.reset_mock()
                self.sleep.reset_mock()
                self.urlopen.side_effect = [
                    io.BytesIO(json.dumps([UPSTREAM_RELEASE]).encode()),
                    http_error(502),
                    io.BytesIO(json.dumps({"assets": assets}).encode()),
                ]
                with patch.dict(os.environ, {"GITHUB_OUTPUT": str(output)}), patch.multiple(
                    planner,
                    REPOSITORY="example/patch",
                    INPUT_TAG="",
                    BACKFILL=False,
                    FORCE_REBUILD=False,
                    ASSET_PREFIX=prefix,
                    RELEASE_SUFFIX=tag_suffix,
                ):
                    self.assertEqual(planner.main(), 0)
                self.assertIn("has_builds=false", output.read_text(encoding="utf-8"))
                self.assertEqual(self.urlopen.call_count, 3)
                self.assertTrue(self.urlopen.call_args.args[0].full_url.endswith(
                    f"/releases/tags/v2.15.1{tag_suffix}"
                ))
                self.sleep.assert_called_once_with(1)

    def test_retry_exhaustion_reports_final_http_status_and_body(self):
        self.urlopen.side_effect = [
            http_error(502), http_error(503), http_error(504), http_error(503, b"still down")
        ]
        with self.assertRaisesRegex(RuntimeError, "HTTP 503: still down"):
            planner.api(PATH, allow_not_found=True)
        self.assertEqual(self.urlopen.call_count, 4)
        self.assertEqual(self.sleep.call_args_list, [call(1), call(2), call(4)])

    def test_optional_not_found_is_immediate(self):
        self.urlopen.side_effect = http_error(404)
        self.assertIsNone(planner.api(PATH, allow_not_found=True))
        self.urlopen.assert_called_once()
        self.sleep.assert_not_called()

    def test_permanent_errors_are_not_retried(self):
        for status in (401, 403, 404):
            with self.subTest(status=status):
                self.urlopen.reset_mock()
                self.urlopen.side_effect = http_error(status)
                with self.assertRaisesRegex(RuntimeError, f"HTTP {status}"):
                    planner.api(PATH)
                self.urlopen.assert_called_once()
        self.sleep.assert_not_called()


if __name__ == "__main__":
    unittest.main()
