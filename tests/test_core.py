"""
核心模块单元测试（tests/test_core.py）
验证 AHP 一致性、轨道可见性、DP 规划、确认式切换回退与兜底阶梯逻辑。
运行方式：python -m unittest discover -s tests -v
"""

from dataclasses import replace
import math
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import patch
import yaml
import numpy as np

from baselines.policies import PAPHPolicy
from core.planner import MarginDPPlanner, compute_ahp_weights
from core.predictor import RollingPredictor
from env.channel_load import build_environment
from env.orbit import _gmst_rad, _propagate_tle_sgp4, build_orbit_trace
from env.traffic import DualPriorityTrafficModel
from exec_layer.fallback import FallbackLadder
from exec_layer.handover_fsm import HandoverFSM


ROOT = Path(__file__).resolve().parent.parent


class TestPAPHCore(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        with open(ROOT / "config" / "scenarios.yaml", "r", encoding="utf-8") as f:
            cls.cfg = yaml.safe_load(f)
        # 短时长用于快速单元测试
        cls.short_cfg = yaml.safe_load(yaml.safe_dump(cls.cfg))
        cls.short_cfg["simulation"]["duration_s"] = 120.0
        cls.orbit = build_orbit_trace(cls.short_cfg, time_offset_s=0.0, extra_horizon_s=100.0)
        cls.env = build_environment(cls.orbit, cls.short_cfg["scenarios"]["validation"], cls.short_cfg["simulation"])

    def test_ahp_weights_consistency(self) -> None:
        w, cr = compute_ahp_weights(self.cfg["paph"]["ahp_pairwise"])
        self.assertAlmostEqual(float(np.sum(w)), 1.0, places=6)
        self.assertLess(cr, 0.10, "AHP 成对比较矩阵一致性比率 CR 必须小于 0.10")

    def test_orbit_visibility_and_delay(self) -> None:
        vis_counts = np.sum(self.orbit.elevation_deg >= self.short_cfg["simulation"]["min_elev_deg"], axis=1)
        self.assertGreater(int(np.min(vis_counts)), 0, "每个时刻至少应有 1 颗可见卫星")
        self.assertGreater(float(np.mean(vis_counts)), 3.0, "中纬度 Walker-Delta 应有多星重叠覆盖")

    def test_forecast_uses_current_load_and_clamps_only_geometry_at_end(self) -> None:
        tick = len(self.orbit.times_s) - 16
        load = self.env.true_load.copy()
        load[tick + 1:] = np.nan  # 未来遥测不应进入预测
        pred = RollingPredictor(replace(self.env, true_load=load), dt_plan=5.0)
        sat = int(np.argmax(self.orbit.elevation_deg[tick]))
        pred.observe_and_calibrate(tick, serving_sat=sat, failed_sat=sat)
        fw = pred.forecast(tick, horizon_H=6)
        mean = float(pred._calibrated_mean()[sat])
        for name, values in vars(fw).items():
            if isinstance(values, np.ndarray):
                self.assertEqual(values.shape, (6, len(self.orbit.sat_ids)))
                self.assertEqual(values.dtype, np.bool_ if name == "gw_reachable" else np.float32)
                self.assertTrue(np.isfinite(values).all())
        for index in range(6):
            h = index + 1
            ft = min(tick + h * pred.step_ticks, len(load) - 1)
            np.testing.assert_array_equal(fw.elev_deg[index], self.orbit.elevation_deg[ft])
            np.testing.assert_array_equal(fw.rem_vis_sec[index], self.orbit.rem_vis_sec[ft])
            np.testing.assert_array_equal(fw.gw_reachable[index], self.orbit.gw_reachable[ft])
            mu = mean + pred.phi ** h * (float(load[tick, sat]) - mean)
            scale = math.sqrt((1 - pred.phi ** (2 * h)) / (1 - pred.phi ** 2))
            sigma = min(0.35, max(0.03, math.sqrt(float(pred.var_est[sat])) * 1.35 * scale))
            self.assertAlmostEqual(float(fw.pred_load[index, sat]), mu, places=6)
            self.assertAlmostEqual(float(fw.sigma_load[index, sat]), sigma, places=6)
            el = float(self.orbit.elevation_deg[ft, sat])
            edge = 0.25 / (1 + math.exp(0.65 * (el - self.env.min_elev_deg - 2)))
            safe_load = 0.5 * math.erfc((mu - 0.89) / (math.sqrt(2) * sigma))
            anomaly = 0.92 * math.exp(-h * pred.dt_plan / 22)
            outage = 1 - (1 - edge) * safe_load * (1 - anomaly) * 0.999
            if el < self.env.min_elev_deg or not fw.gw_reachable[index, sat]:
                outage = 0.995
            self.assertAlmostEqual(float(fw.pred_outage[index, sat]), min(outage, 0.995), places=6)

    def test_candidate_fallback_is_local_and_exclusions_only_affect_first_step(self) -> None:
        fw = RollingPredictor(self.env, dt_plan=5.0).forecast(0, horizon_H=4)
        fw.elev_deg.fill(0.0)
        fw.elev_deg[:, :3] = [[35, 36, 27], [26, 27, 12], [5, 12, 17], [33, 34, 35]]
        fw.gw_reachable.fill(True)
        fw.rem_vis_sec.fill(60)
        fw.pred_load.fill(0.2)
        fw.pred_delay_ms[:, :3] = [10, 30, 20]
        fw.sigma_load.fill(0.05)
        fw.pred_outage.fill(0.01)
        fw.sigma_outage.fill(0.01)
        planner = MarginDPPlanner(25, 2, self.cfg["paph"]["ahp_pairwise"])
        self.assertEqual(planner._candidate_layers(fw, 4, {0}), [[1], [0, 1], [2], [0, 2]])
        self.assertEqual(planner._candidate_layers(fw, 1, {0, 1}), [[0, 1]])

    def test_planner_produces_primary_and_backup(self) -> None:
        pred = RollingPredictor(self.env, dt_plan=5.0)
        pred.observe_and_calibrate(0)
        fw = pred.forecast(0, horizon_H=12)
        planner = MarginDPPlanner(
            min_elev_deg=25.0,
            max_candidates_K=6,
            ahp_pairwise=self.cfg["paph"]["ahp_pairwise"],
            use_margin=True,
        )
        res = planner.solve(fw, curr_sat=-1)
        self.assertEqual(len(res.primary_seq), 12)
        self.assertIsNotNone(res.backup_sat)
        self.assertNotEqual(res.primary_sat, res.backup_sat)

    def test_mbb_rollback_on_faulty_target(self) -> None:
        fsm = HandoverFSM(dt_sim=0.5, confirm_delay_s=0.5, use_mbb=True)
        # 找两颗在 t=0 可见的星，人为把目标星标为硬故障
        vis = np.where((self.orbit.elevation_deg[0] >= 30.0) & self.orbit.gw_reachable[0])[0]
        self.assertGreaterEqual(len(vis), 2)
        s_curr, s_bad = int(vis[0]), int(vis[1])
        orig = bool(self.env.hard_fault_mask[1, s_bad])
        self.env.hard_fault_mask[1, s_bad] = True
        try:
            o1 = fsm.request_handover(s_curr, s_bad, tick=0, env=self.env)
            self.assertEqual(o1.active_sat, s_curr)
            self.assertEqual(o1.ho_interruption_s, 0.0)
            o2 = fsm.tick_pending(s_curr, tick=1, env=self.env)
            self.assertTrue(o2.confirm_failed)
            self.assertTrue(o2.rolled_back)
            self.assertEqual(o2.active_sat, s_curr)
        finally:
            self.env.hard_fault_mask[1, s_bad] = orig

    def test_fallback_ladder_l2_on_primary_fail(self) -> None:
        fb = FallbackLadder(enable_fallback=True)
        vis = np.where(
            (self.orbit.elevation_deg[0] >= 30.0)
            & self.orbit.gw_reachable[0]
            & (~self.env.hard_fault_mask[0])
            & (self.env.true_load[0] < 0.80)
        )[0]
        if len(vis) >= 3:
            dec = fb.resolve(
                tick=0,
                curr_sat=int(vis[0]),
                primary_sat=int(vis[1]),
                backup_sat=int(vis[2]),
                env=self.env,
                primary_failed=True,
            )
            self.assertEqual(dec.level, "L2")
            self.assertEqual(dec.target_sat, int(vis[2]))

    def test_fallback_does_not_peek_unattempted_target_fault(self) -> None:
        fb = FallbackLadder(enable_fallback=True)
        vis = np.where((self.orbit.elevation_deg[0] >= 30.0) & self.orbit.gw_reachable[0])[0]
        self.assertGreaterEqual(len(vis), 3)
        s_curr, s_primary, s_backup = int(vis[0]), int(vis[1]), int(vis[2])
        orig = bool(self.env.hard_fault_mask[0, s_primary])
        self.env.hard_fault_mask[0, s_primary] = True
        try:
            # 未进入 failed_sats 时，不应偷看非服务星 hard_fault_mask 跳过 L1
            dec = fb.resolve(0, s_curr, s_primary, s_backup, self.env, primary_failed=False)
            self.assertEqual(dec.level, "L1")
            self.assertEqual(dec.target_sat, s_primary)
            # 确认失败加入 failed_sats 后才切到 L2 备份
            dec2 = fb.resolve(0, s_curr, s_primary, s_backup, self.env, primary_failed=False, failed_sats={s_primary})
            self.assertEqual(dec2.level, "L2")
            self.assertEqual(dec2.target_sat, s_backup)
        finally:
            self.env.hard_fault_mask[0, s_primary] = orig

    def test_traffic_l4_drops_critical_on_hard_disconnect(self) -> None:
        traffic = DualPriorityTrafficModel(max_queue_packets=80)
        traffic.step(link_up=False, degraded_l4=True, sat_load=0.5, snr_db=12.0, snr_th_db=5.5, hard_disconnect=True)
        self.assertEqual(traffic.stats.critical_dropped, 1)
        self.assertEqual(traffic.stats.critical_sent, 0)
        # 无硬断连且满足低阶保底编码门限时允许抢救窄带信令
        traffic.step(link_up=False, degraded_l4=True, sat_load=0.5, snr_db=4.5, snr_th_db=5.5, hard_disconnect=False)
        self.assertEqual(traffic.stats.critical_sent, 1)

    def test_predictor_returns_pre_update_residual_and_consistent_scale(self) -> None:
        pred = RollingPredictor(self.env, dt_plan=5.0)
        self.assertAlmostEqual(pred.phi_sim, pred.phi ** (pred.dt_sim / pred.dt_plan), places=6)
        sat = int(np.argmax(self.orbit.elevation_deg[0]))
        expected_res = float(self.env.true_load[0, sat] - pred.last_pred_one_step[sat])
        info = pred.observe_and_calibrate(0, serving_sat=sat)
        self.assertAlmostEqual(info["serving_residual"], expected_res, places=6)
        # forecast() 建立锚点后，后续微步长应基于锚点输出多步外推偏差
        pred.forecast(0, horizon_H=4)
        self.assertEqual(pred._plan_anchor_tick, 0)
        info_next = pred.observe_and_calibrate(1, serving_sat=sat)
        self.assertGreater(info_next["serving_sigma"], 0.0)

    def test_planner_chance_penalty_not_double_counted_and_incremental_alignment(self) -> None:
        pred = RollingPredictor(self.env, dt_plan=5.0)
        pred.observe_and_calibrate(0)
        fw0 = pred.forecast(0, horizon_H=8)
        fw0.elev_deg.fill(45.0)
        fw0.gw_reachable.fill(True)
        fw0.rem_vis_sec.fill(100.0)
        fw0.pred_load.fill(0.3)
        fw0.sigma_load.fill(0.05)
        fw0.pred_delay_ms.fill(20.0)
        fw0.pred_outage.fill(0.05)
        fw0.sigma_outage.fill(0.01)

        p_margin = MarginDPPlanner(25.0, 4, self.cfg["paph"]["ahp_pairwise"], chance_epsilon=0.08, use_margin=True)
        res = p_margin.solve(fw0, curr_sat=-1)
        # 手算单次违约惩罚：总风险 R = 8 * (-ln(0.95))
        total_r = 8 * (-math.log(0.95))
        budget = -math.log(0.92)
        stage_c = p_margin._node_stage_cost(fw0, 0, res.primary_sat)
        expected_cost = 8 * stage_c + 12.0 * max(0.0, total_r - budget)
        self.assertAlmostEqual(res.primary_cost, expected_cost, places=5)

        # 物理时刻严格对齐（前进 1 个规划步，seam_tick 与缓存层 tick 精确重合）时启用增量更新
        fw_aligned = pred.forecast(fw0.step_ticks, horizon_H=8)
        res_aligned = p_margin.solve(fw_aligned, curr_sat=res.primary_sat, incremental_layers=4)
        self.assertTrue(res_aligned.is_incremental)

        # 物理时刻超出缓存覆盖范围时应回退全量 DP
        fw_out_of_range = pred.forecast(30, horizon_H=8)
        res_unaligned = p_margin.solve(fw_out_of_range, curr_sat=res.primary_sat, incremental_layers=7)
        self.assertFalse(res_unaligned.is_incremental)

    def test_paph_policy_does_not_double_plan_at_tick_zero(self) -> None:
        policy = PAPHPolicy(self.env, self.short_cfg)
        with patch.object(policy.predictor, "observe_and_calibrate", wraps=policy.predictor.observe_and_calibrate) as obs, \
             patch.object(policy.planner, "solve", wraps=policy.planner.solve) as slv:
            sat0 = policy.initial_sat()
            self.assertEqual(obs.call_count, 1)
            self.assertEqual(slv.call_count, 1)
            policy.step(0, sat0, prev_link_outage=False)
            self.assertEqual(obs.call_count, 1)
            self.assertEqual(slv.call_count, 1)
            self.assertEqual(policy.replan_count, 1)

    def test_tle_epoch_median_gmst_and_error_origin(self) -> None:
        self.assertAlmostEqual(_gmst_rad(2451545.0), math.radians((67310.54841 % 86400.0) / 240.0), places=9)
        seen_calls = []

        class FakeSatrec:
            def __init__(self, jd: float, fr: float, err: int):
                self.jdsatepoch = jd
                self.jdsatepochF = fr
                self._err = err

            @classmethod
            def twoline2rv(cls, l1: str, l2: str):
                if "ERR" in l1:
                    return cls(2460000.0, 0.5, 1)
                return cls(2460000.0, 0.5, 0)

            def sgp4(self, jd: float, fr: float):
                seen_calls.append((jd, fr))
                return self._err, (7000.0, 0.0, 0.0), (0.0, 7.5, 0.0)

        fake_api = types.ModuleType("sgp4.api")
        fake_api.Satrec = FakeSatrec
        fake_pkg = types.ModuleType("sgp4")
        fake_pkg.api = fake_api
        tle = b"SAT-OK\n1 00001U\n2 00001\nSAT-ERR\n1 00002U ERR\n2 00002\n"
        with patch.dict(sys.modules, {"sgp4": fake_pkg, "sgp4.api": fake_api}):
            ecef, ids, _ = _propagate_tle_sgp4(tle, np.array([0.0]), 0.0)
        self.assertEqual(ids, ["SAT-OK", "SAT-ERR"])
        self.assertEqual(seen_calls[0], (2460000, 0.5))
        gmst = _gmst_rad(2460000.5)
        np.testing.assert_allclose(ecef[0, 0], [7000.0 * math.cos(gmst), -7000.0 * math.sin(gmst), 0.0], atol=1e-6)
        np.testing.assert_array_equal(ecef[0, 1], [0.0, 0.0, 0.0])


if __name__ == "__main__":
    unittest.main()
