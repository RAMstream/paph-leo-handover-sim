"""
机制一 · 预测与滚动校准模块（core/predictor.py）
================================================
对应汇报第 6、8 页：
- 轨道几何：确定性外推（直接查表 SGP4 / Walker-Delta 离线预计算轨迹）。
- 路径负载与中断风险：统计外推，不仅给出期望值 (L_hat, O_hat)，还给出随预测步长增长的
  不确定度区间 (sigma_L, sigma_O)。
- 滚动校准：持续比对预测值与实测遥测值，使用 EWMA 更新系统性偏差与残差标准差，
  并对近期发生确认失败/链路故障的卫星施加速衰的短期风险修正（不偷看未来故障）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Optional
import math
import numpy as np
from scipy.stats import norm

from env.channel_load import NetworkEnvironment


@dataclass
class ForecastWindow:
    """面向未来 H 步 (t + Δt, ..., t + H·Δt) 的预测输出（带不确定度）。"""

    start_tick: int
    horizon_H: int
    step_ticks: int
    elev_deg: np.ndarray        # (H, N)
    rem_vis_sec: np.ndarray     # (H, N)
    gw_reachable: np.ndarray    # (H, N)
    pred_delay_ms: np.ndarray   # (H, N)
    pred_load: np.ndarray       # (H, N)
    sigma_load: np.ndarray      # (H, N)
    pred_outage: np.ndarray     # (H, N)
    sigma_outage: np.ndarray    # (H, N)


class RollingPredictor:
    """
    结合确定性星历、统计外推与在线残差校准的预测器。
    严格因果：在时刻 tick 只能访问 <= tick 的历史观测，绝不窥视未来真实状态。
    """

    def __init__(
        self,
        env: NetworkEnvironment,
        dt_plan: float,
        ewma_alpha: float = 0.25,
        enable_calibration: bool = True,
    ) -> None:
        self.env = env
        self.orbit = env.orbit
        self.dt_sim = env.orbit.dt_sim
        self.dt_plan = dt_plan
        self.step_ticks = max(1, int(round(dt_plan / self.dt_sim)))
        self.ewma_alpha = ewma_alpha
        self.enable_calibration = enable_calibration

        N = len(self.orbit.sat_ids)
        # 预测器初始先验均值存在系统性低估偏差（测试滚动校准机制是否能纠偏）
        self.prior_mean = np.clip(env.base_mean_load - env.pred_bias_drift, 0.08, 0.85).astype(np.float32)
        self.phi = float(env.ar1_phi)
        self.base_sigma = float(env.ar1_sigma_step)
        # 微步长 AR(1) 参数与规划周期尺度的方差换算系数（避免 0.5s 与 5s 时间尺度混用）
        self.phi_sim = float(self.phi ** (self.dt_sim / self.dt_plan))
        self._var_sim_to_plan = float((1.0 - self.phi ** 2) / max(1.0 - self.phi_sim ** 2, 1e-6))

        # 在线滚动校准状态
        self.bias_est = np.zeros(N, dtype=np.float32)          # 逐星负载偏差估计 b_s
        self.global_bias = 0.0                                 # 全局偏差估计（缓解新星冷启动）
        init_var_sim = (self.base_sigma ** 2) / self._var_sim_to_plan
        self.var_sim_est = np.full(N, init_var_sim, dtype=np.float32)
        self.var_est = np.full(N, self.base_sigma ** 2, dtype=np.float32)
        self.obs_count = np.zeros(N, dtype=np.int32)
        self.last_obs_load = self.prior_mean.copy()
        self.last_pred_one_step = self.prior_mean.copy()
        self._plan_anchor_tick: Optional[int] = None
        self._plan_anchor_load: Optional[np.ndarray] = None

        # 短期异常风险记忆（如某星刚发生雨衰/硬故障/确认失败，按时间衰减）
        self.anomaly_risk = np.zeros(N, dtype=np.float32)
        self.last_update_tick = 0

    def observe_and_calibrate(
        self,
        tick: int,
        serving_sat: Optional[int] = None,
        failed_sat: Optional[int] = None,
    ) -> Dict[str, float]:
        """
        使用当前时刻的遥测观测更新预测器偏差与不确定度模型。
        返回当前服务星的实测与预测残差，供机制四监控模块使用。
        """
        dt_elapsed = max(0.0, (tick - self.last_update_tick) * self.dt_sim)
        self.last_update_tick = tick
        # 异常风险记忆指数衰减（半衰期约 18 s）
        if dt_elapsed > 0:
            self.anomaly_risk *= math.exp(-dt_elapsed / 25.0)

        # 地面信关站可周期性收集当前所有可见卫星的轻量负载遥测
        vis_mask = self.orbit.elevation_deg[tick] >= (self.env.min_elev_deg - 3.0)
        obs_load = self.env.true_load[tick]

        # 在覆盖 last_pred_one_step 之前计算真实微步预测残差
        residual = obs_load - self.last_pred_one_step
        mean_err = obs_load - self.prior_mean

        if self.enable_calibration:
            alpha_v = self.ewma_alpha
            alpha_b = min(self.ewma_alpha * (self.dt_sim / self.dt_plan), self.ewma_alpha)
            idx = np.where(vis_mask)[0]
            if len(idx) > 0:
                self.bias_est[idx] = (1.0 - alpha_b) * self.bias_est[idx] + alpha_b * mean_err[idx]
                err_sq = residual[idx] ** 2
                min_var_sim = ((0.4 * self.base_sigma) ** 2) / self._var_sim_to_plan
                max_var_sim = (0.28 ** 2) / self._var_sim_to_plan
                self.var_sim_est[idx] = np.clip(
                    (1.0 - alpha_v) * self.var_sim_est[idx] + alpha_v * err_sq,
                    min_var_sim,
                    max_var_sim,
                )
                self.var_est[idx] = np.clip(
                    self.var_sim_est[idx] * self._var_sim_to_plan,
                    (0.4 * self.base_sigma) ** 2,
                    0.28 ** 2,
                )
                self.obs_count[idx] += 1
                self.global_bias = (1.0 - 0.10) * self.global_bias + 0.10 * float(np.mean(mean_err[idx]))

        self.last_obs_load = np.where(vis_mask, obs_load, self.last_obs_load)

        # 更新下一次微步长一步预测基准（供下个监控步比对真实残差）
        calib_mu = self._calibrated_mean()
        self.last_pred_one_step = np.clip(
            calib_mu + self.phi_sim * (self.last_obs_load - calib_mu),
            0.05,
            0.98,
        )

        # 若观测到某星当前链路中断/弱信噪比，或切换确认失败，立即提高该星短期风险记忆
        if serving_sat is not None and 0 <= serving_sat < len(self.anomaly_risk):
            if self.env.link_outage_raw[tick, serving_sat]:
                self.anomaly_risk[serving_sat] = min(0.95, max(self.anomaly_risk[serving_sat], 0.78))
            elif self.env.effective_snr_db[tick, serving_sat] < self.env.snr_threshold_db + 1.5:
                self.anomaly_risk[serving_sat] = min(0.90, max(self.anomaly_risk[serving_sat], 0.45))

        if failed_sat is not None and 0 <= failed_sat < len(self.anomaly_risk):
            self.anomaly_risk[failed_sat] = 0.92

        # 输出服务星当前真实预测偏差与对应不确定度，供机制四软触发判定
        info = {"serving_residual": 0.0, "serving_sigma": self.base_sigma, "serving_load": 0.0}
        if serving_sat is not None and 0 <= serving_sat < len(obs_load):
            if (
                self._plan_anchor_tick is not None
                and self._plan_anchor_load is not None
                and tick > self._plan_anchor_tick
            ):
                steps_elapsed = (tick - self._plan_anchor_tick) * self.dt_sim / self.dt_plan
                phi_e = self.phi ** steps_elapsed
                mu_s = float(calib_mu[serving_sat])
                anchor_pred = float(
                    np.clip(mu_s + phi_e * (float(self._plan_anchor_load[serving_sat]) - mu_s), 0.05, 0.98)
                )
                denom = max(1.0 - self.phi ** 2, 1e-6)
                var_scale_e = math.sqrt(max(0.0, (1.0 - self.phi ** (2.0 * steps_elapsed)) / denom))
                anchor_sigma = float(np.clip(math.sqrt(float(self.var_est[serving_sat])) * var_scale_e, 0.03, 0.35))
                info["serving_residual"] = float(obs_load[serving_sat] - anchor_pred)
                info["serving_sigma"] = anchor_sigma
            else:
                info["serving_residual"] = float(residual[serving_sat])
                info["serving_sigma"] = float(math.sqrt(float(self.var_sim_est[serving_sat])))
            info["serving_load"] = float(obs_load[serving_sat])
        return info

    def _calibrated_mean(self) -> np.ndarray:
        """融合单星校准偏差与全局冷启动偏差，得到校准后的长期均值估计。"""
        if not self.enable_calibration:
            return self.prior_mean
        # 观测次数少的卫星更多借用全局偏差估计（应对第 16 页冷启动边界）
        w_local = np.minimum(self.obs_count / 6.0, 1.0).astype(np.float32)
        eff_bias = w_local * self.bias_est + (1.0 - w_local) * self.global_bias
        return np.clip(self.prior_mean + eff_bias, 0.08, 0.92)

    def forecast(self, tick: int, horizon_H: int) -> ForecastWindow:
        """
        生成未来 H 个规划步 (t + Δt ... t + H·Δt) 的预测矩阵与不确定度矩阵。
        """
        if horizon_H < 0:
            raise ValueError("horizon_H 不能为负数")
        # 每行对应一个未来规划步。超出离线轨迹的步继续使用最后一帧几何。
        steps = np.arange(1, horizon_H + 1)
        ticks = np.minimum(tick + steps * self.step_ticks, len(self.orbit.elevation_deg) - 1)
        elev = self.orbit.elevation_deg[ticks]
        gw_reach = self.orbit.gw_reachable[ticks]

        calib_mu = self._calibrated_mean()
        vis_now = self.orbit.elevation_deg[tick] >= (self.env.min_elev_deg - 3.0)
        cur_load = np.where(vis_now, self.env.true_load[tick], calib_mu)
        # 记录本次规划锚点，供后续微步长软触发计算多步外推偏差
        self._plan_anchor_tick = tick
        self._plan_anchor_load = cur_load.copy()
        cold_factor = np.where(self.obs_count < 4, 1.35, 1.0).astype(np.float32)
        sigma_step = np.sqrt(self.var_est) * cold_factor

        # 逐步系数沿卫星轴广播。负载和短期风险用单精度，合成概率用双精度。
        h = range(1, horizon_H + 1)
        phi_h = np.array([self.phi ** i for i in h], dtype=np.float32)[:, None]
        denom = max(1.0 - self.phi ** 2, 1e-6)
        var_scale = np.array([math.sqrt((1.0 - self.phi ** (2 * i)) / denom) for i in h],
                             dtype=np.float32)[:, None]
        decay = np.array([math.exp(-(i * self.dt_plan) / 22.0) for i in h], dtype=np.float32)[:, None]
        pred_load = np.clip(calib_mu + phi_h * (cur_load - calib_mu), 0.05, 0.98)
        sigma_load = np.clip(sigma_step * var_scale, 0.03, 0.35)

        # M/M/1 排队时延与可达出口的传播时延。
        q_ms = 9.0 * pred_load / np.maximum(1.0 - np.minimum(pred_load, 0.95), 0.05)
        pred_delay = np.where(gw_reach, self.orbit.prop_delay_ms[ticks] + q_ms, 999.0)

        # 边缘遮挡、过载尾风险、短期异常记忆和本底故障率独立合成。
        below = elev < self.env.min_elev_deg
        el_margin = elev - self.env.min_elev_deg
        p_edge = 1.0 / (1.0 + np.exp(0.65 * (el_margin - 2.0)))
        p_edge = np.where(below, 1.0, p_edge * 0.25)
        z_cong = (0.89 - pred_load) / np.maximum(sigma_load, 0.02)
        p_cong = 1.0 - norm.cdf(z_cong)
        p_anom = self.anomaly_risk * decay
        p_base = 0.001
        p_out = 1.0 - (1.0 - np.clip(p_edge, 0.0, 1.0)) * (1.0 - np.clip(p_cong, 0.0, 1.0)) * (
            1.0 - np.clip(p_anom, 0.0, 0.95)
        ) * (1.0 - p_base)
        p_out = np.where(below | ~gw_reach, 0.995, np.clip(p_out, 0.0005, 0.995))
        sigma_outage = np.clip(
            0.008 * np.sqrt(steps[:, None]) + 0.30 * p_out * (1.0 - p_out) + 0.20 * sigma_load,
            0.005, 0.30,
        )

        return ForecastWindow(
            start_tick=tick,
            horizon_H=horizon_H,
            step_ticks=self.step_ticks,
            elev_deg=elev,
            rem_vis_sec=self.orbit.rem_vis_sec[ticks],
            gw_reachable=gw_reach,
            pred_delay_ms=pred_delay,
            pred_load=pred_load,
            sigma_load=sigma_load,
            pred_outage=p_out.astype(np.float32),
            sigma_outage=sigma_outage.astype(np.float32),
        )
