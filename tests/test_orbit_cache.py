"""单终端轨道预计算缓存的输入隔离、损坏恢复和兼容性。"""

from dataclasses import fields
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np
import yaml

from env import orbit


class TestOrbitCache(unittest.TestCase):
    def setUp(self):
        config = Path(__file__).resolve().parents[1] / "config" / "scenarios.yaml"
        self.cfg = yaml.safe_load(config.read_text(encoding="utf-8"))
        self.cfg["simulation"]["duration_s"] = 2.0
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "trace.npz"

    def build(self, offset=0.0, extra=1.0):
        return orbit.build_orbit_trace(self.cfg, offset, extra, self.path)

    def assert_same_trace(self, actual, expected):
        for field in fields(expected):
            np.testing.assert_array_equal(getattr(actual, field.name), getattr(expected, field.name))

    def test_cache_hit_ignores_policy_and_scenario_parameters(self):
        first = self.build()
        self.cfg["scenarios"]["test"]["seed"] += 1
        self.cfg["paph"]["chance_epsilon"] = 0.03
        with patch.object(orbit, "_propagate_walker_delta", side_effect=AssertionError("重复外推")):
            self.assert_same_trace(self.build(), first)

    def test_same_cache_path_tracks_geometry_inputs(self):
        self.build()
        sim = self.cfg["simulation"]
        constellation = self.cfg["constellation"]
        gateway = constellation["gateways"][0]
        with patch.object(orbit, "_propagate_walker_delta", wraps=orbit._propagate_walker_delta) as propagate:
            shifted = self.build(offset=1850.0)
            self.assertEqual(propagate.call_count, 1)
            self.assertEqual(self.build(offset=1850.0, extra=2.0).times_s[-1], 4.0)
            self.assertEqual(propagate.call_count, 2)
            self.assertEqual(shifted.times_s[-1], 3.0)
            for target, key, value in (
                (sim, "dt_sim", 0.25),
                (sim, "duration_s", 3.0),
                (sim, "min_elev_deg", 35.0),
                (constellation, "altitude_km", 600.0),
                (constellation, "user_lat_deg", 40.5),
                (gateway, "base_terrestrial_ms", 20.0),
            ):
                with self.subTest(key=key):
                    before = propagate.call_count
                    target[key] = value
                    self.build(offset=1850.0, extra=2.0)
                    self.assertEqual(propagate.call_count, before + 1)

    def test_tle_requires_file_and_rebuilds_on_content_change(self):
        self.build()
        tle = self.path.with_suffix(".tle")
        self.cfg["constellation"].update(mode="tle", tle_path=tle)
        with self.assertRaisesRegex(FileNotFoundError, "TLE"):
            self.build()

        # 只检验缓存与输入字节的绑定，离线测试无需安装可选 sgp4。
        def propagate(data, times, offset):
            return orbit._propagate_walker_delta(times, offset, 550.0, 53.0, 36, 24)

        with patch.object(orbit, "_propagate_tle_sgp4", side_effect=propagate) as sgp4:
            tle.write_bytes(b"first")
            self.build()
            self.build()
            tle.write_bytes(b"other")
            self.build()
            self.assertEqual([call.args[0] for call in sgp4.call_args_list], [b"first", b"other"])
        self.cfg["constellation"]["mode"] = "invalid"
        with self.assertRaisesRegex(ValueError, "constellation.mode"):
            self.build()

    def test_direct_npz_round_trip_and_recovery_from_old_or_damaged_cache(self):
        first = self.build()
        first.save_npz(self.path)
        self.assert_same_trace(orbit.OrbitTrace.load_npz(self.path), first)
        self.assert_same_trace(self.build(), first)
        with np.load(self.path, allow_pickle=False) as data:
            damaged = dict(data.items())
        damaged["elevation_deg"][0, 0] = -91.0
        np.savez(self.path, **damaged)
        with self.assertRaisesRegex(ValueError, "校验失败"):
            orbit.OrbitTrace.load_npz(self.path)
        self.assert_same_trace(self.build(), first)
        self.path.write_bytes(b"truncated")
        self.assert_same_trace(self.build(), first)

    def test_write_failure_preserves_old_cache_and_removes_temporary_file(self):
        first = self.build()
        with patch.object(orbit.np, "savez", side_effect=OSError("disk full")):
            with self.assertRaisesRegex(OSError, "disk full"):
                self.build(offset=1850.0)
            self.assert_same_trace(self.build(), first)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])
