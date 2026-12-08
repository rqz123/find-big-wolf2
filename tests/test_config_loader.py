from __future__ import annotations

import os
import tempfile
import unittest

import yaml

from utils.config_loader import load_config, local_config_path, save_config


class ConfigOverlayTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "config.yaml")
        with open(self.path, "w", encoding="utf-8") as f:
            yaml.safe_dump(
                {
                    "camera": {"device_index": 0, "fps_high": 15},
                    "detection": {
                        "contour_min_area": 800,
                        "lighting_state_regions": [[0.5, 0.1, 0.6, 0.3]],
                    },
                },
                f,
            )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _write_local(self, data) -> None:
        with open(local_config_path(self.path), "w", encoding="utf-8") as f:
            yaml.safe_dump(data, f)

    def test_local_path_sits_next_to_shared_config(self) -> None:
        self.assertEqual(
            local_config_path(self.path),
            os.path.join(self.tmp.name, "config.local.yaml"),
        )

    def test_overlay_merges_dicts_and_replaces_lists(self) -> None:
        self._write_local(
            {"camera": {"frame_width": 1280}, "detection": {"lighting_state_regions": []}}
        )

        cfg = load_config(self.path)

        self.assertEqual(cfg["camera"]["fps_high"], 15)
        self.assertEqual(cfg["camera"]["frame_width"], 1280)
        self.assertEqual(cfg["detection"]["contour_min_area"], 800)
        self.assertEqual(cfg["detection"]["lighting_state_regions"], [])

    def test_save_with_overlay_leaves_shared_config_untouched(self) -> None:
        with open(self.path, encoding="utf-8") as f:
            shared_before = f.read()
        self._write_local({"detection": {"contour_min_area": 2400}})
        cfg = load_config(self.path)
        cfg["camera"]["device_index"] = 2

        save_config(cfg, self.path)

        with open(self.path, encoding="utf-8") as f:
            self.assertEqual(f.read(), shared_before)
        with open(local_config_path(self.path), encoding="utf-8") as f:
            local = yaml.safe_load(f)
        self.assertEqual(local["camera"], {"device_index": 2})
        self.assertEqual(local["detection"], {"contour_min_area": 2400})
        self.assertEqual(load_config(self.path)["camera"]["device_index"], 2)

    def test_save_without_overlay_writes_shared_config(self) -> None:
        cfg = load_config(self.path)
        cfg["camera"]["device_index"] = 3

        save_config(cfg, self.path)

        self.assertFalse(os.path.exists(local_config_path(self.path)))
        self.assertEqual(load_config(self.path)["camera"]["device_index"], 3)


if __name__ == "__main__":
    unittest.main()
