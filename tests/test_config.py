"""Portable defaults, and no server paths in what the browser receives."""
import asyncio
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from backend import app as app_module, config, gis, inputs, step1, step2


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
        response = asyncio.run(app_module.health(None))
        body = json.loads(response.body)
        self.assertEqual(set(body), {"status", "input_dir_found", "boundary_found", "missing_inputs"})
        self.assertEqual((response.status_code, body["status"], body["missing_inputs"]), (200, "ok", []))

    def test_health_reports_missing_inputs(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(config, "INPUT_DIR", Path(tmp)):
            for name in inputs.required_files():
                (Path(tmp) / name).touch()
            self.assertEqual(asyncio.run(app_module.health(None)).status_code, 200)
            (Path(tmp) / "Soil_HSG.dbf").unlink()   # a shapefile is unusable without it
            response = asyncio.run(app_module.health(None))
        self.assertEqual(response.status_code, 503)
        self.assertEqual(json.loads(response.body)["missing_inputs"], ["Soil_HSG.dbf"])
        self.assertNotIn(tmp, response.body.decode())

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


class Settings(unittest.TestCase):
    def config_value(self, name, **env):
        """A config value as a fresh process sees it with these environment variables."""
        out = subprocess.run([sys.executable, "-c", f"from backend import config; print(repr(config.{name}))"],
                             cwd=config.APP_DIR, env={**os.environ, **env}, capture_output=True, text=True, check=True)
        return out.stdout.strip()

    def test_empty_results_dir_disables_saving(self):
        self.assertEqual(self.config_value("RESULTS_DIR", GI_PLACE_RESULTS_DIR=""), "None")
        with mock.patch.object(config, "RESULTS_DIR", None), \
                mock.patch.object(Path, "mkdir", side_effect=AssertionError("wrote to disk")), \
                mock.patch.object(Path, "write_text", side_effect=AssertionError("wrote to disk")):
            self.assertIsNone(step1.save_results("id", None, {}, {}))
            self.assertIsNone(step2.save_results("id", None, None, "01_roof_bioswale", {}))

    def test_buffer_limit(self):
        self.assertEqual(self.config_value("MAX_BUFFER_FT", GI_PLACE_MAX_BUFFER_FT="1000"), "1000.0")
        self.assertEqual(step1.settings_info()["riparian_buffer_ft"]["max"], config.MAX_BUFFER_FT)
        step1.Step1Settings.parse({"riparian_buffer_ft": config.MAX_BUFFER_FT})
        with self.assertRaises(gis.SelectionError):
            step1.Step1Settings.parse({"riparian_buffer_ft": config.MAX_BUFFER_FT + 1})


if __name__ == "__main__":
    unittest.main()
