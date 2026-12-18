"""Portable defaults, and no server paths in what the browser receives."""
import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from backend import app as app_module, config, gis, step1


class InputFolder(unittest.TestCase):
    def test_lookup_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            in_repo, beside = repo / "data" / "Inputs", Path(tmp) / "GI_Dashboard" / "Inputs"
            with mock.patch.object(config, "APP_DIR", repo), mock.patch.dict(os.environ):
                os.environ.pop("GI_PLACE_INPUT_DIR", None)
                self.assertEqual(config._input_dir(), in_repo)      # neither exists: the documented place
                beside.mkdir(parents=True)
                self.assertEqual(config._input_dir(), beside)
                in_repo.mkdir(parents=True)
                self.assertEqual(config._input_dir(), in_repo)
                os.environ["GI_PLACE_INPUT_DIR"] = "/elsewhere"
                self.assertEqual(config._input_dir(), Path("/elsewhere"))


class NoServerPaths(unittest.TestCase):
    def test_health(self):
        body = json.loads(asyncio.run(app_module.health(None)).body)
        self.assertEqual(set(body), {"status", "input_dir_found", "boundary_found"})
        self.assertEqual(body["status"], "ok")

    def test_missing_inputs_message(self):
        with tempfile.TemporaryDirectory() as tmp:
            for folder in (Path(tmp), Path(tmp) / "missing"):
                with mock.patch.object(config, "INPUT_DIR", folder), self.assertLogs("gi_place", "ERROR") as logs:
                    with self.assertRaises(gis.DataError) as ctx:
                        gis.get_boundary.__wrapped__()
                self.assertNotIn(tmp, str(ctx.exception))
                self.assertIn(tmp, logs.output[0])                  # the full path is in the server log

    def test_save_error_message(self):
        with self.assertLogs("gi_place", "ERROR") as logs:
            text = step1.save_error_message(PermissionError(13, "Permission denied", "/srv/private/results"))
        self.assertNotIn("/srv", text)
        self.assertIn("/srv/private/results", logs.output[0])


if __name__ == "__main__":
    unittest.main()
