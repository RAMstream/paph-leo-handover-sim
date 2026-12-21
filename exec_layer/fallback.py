"""
四级兜底阶梯模块（exec_layer/fallback.py）
==========================================
对应汇报第 12 页：
- L1 主序列：规划输出的推荐目标星，正常执行；
- L2 备份候选：主目标确认失败或突然不可用时，直接启用随规划同步产出的次优备份星；
- L3 保持当前星：主备均不可靠而当前星仍可见时，暂不切换（接受降质，维持服务不掉线）；
- L4 业务降级：当在用链路严重拥塞或边缘弱信号时，优先保障信令与关键数据，普通业务排队兜底。

追求“降级可控”，每一级的停留步数与代价都会明确写入最终评估报告。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional
import numpy as np

from env.channel_load import NetworkEnvironment


@dataclass
class FallbackDecision:
    level: str              # "L1" | "L2" | "L3" | "L4"
    target_sat: int
    degrade_traffic: bool   # 是否启用 L4 业务降级队列
    reason: str = ""


class FallbackLadder:
    """执行期逐级降级决策器。"""

    def __init__(self, enable_fallback: bool = True) -> None:
        self.enable_fallback = enable_fallback
        self.level_ticks = {"L1": 0, "L2": 0, "L3": 0, "L4": 0}

    def resolve(
        self,
        tick: int,
        curr_sat: int,
        primary_sat: int,
        backup_sat: Optional[int],
        env: NetworkEnvironment,
        primary_failed: bool = False,
        failed_sats: Optional[set[int]] = None,
    ) -> FallbackDecision:
        """根据当前服务星观测与主/备候选状态，按 L1 → L2 → L3 → L4 阶梯给出执行动作。
        严格因果：不对未尝试连接的非服务星偷看硬故障掩码、真实 SNR 或真实瞬时负载。
        """
        if not self.enable_fallback:
            self.level_ticks["L1"] += 1
            return FallbackDecision("L1", primary_sat, False, "未开启兜底阶梯，直行主序列")

        blocked = set(failed_sats) if failed_sats is not None else set()
        n_sats = len(env.orbit.sat_ids)

        def _geo_reachable(sat_idx: int) -> bool:
            return (
                0 <= sat_idx < n_sats
                and bool(env.orbit.elevation_deg[tick, sat_idx] >= env.min_elev_deg)
                and bool(env.orbit.gw_reachable[tick, sat_idx])
            )

        # 1. L1：主序列目标几何可达且不在已失败隔离集中
        if not primary_failed and primary_sat >= 0 and primary_sat not in blocked and _geo_reachable(primary_sat):
            if primary_sat == curr_sat:
                # 当前服务星自身状态属于因果可知观测
                if not env.link_outage_raw[tick, curr_sat]:
                    if env.is_link_degraded(tick, curr_sat):
                        self.level_ticks["L4"] += 1
                        return FallbackDecision("L4", curr_sat, True, "主序列链路降质，启用 L4 业务降级")
                    self.level_ticks["L1"] += 1
                    return FallbackDecision("L1", curr_sat, False, "主序列正常执行")
            else:
                # 目标星是否健康由 HandoverFSM 真实执行 MBB 握手确认与失败回退
                self.level_ticks["L1"] += 1
                return FallbackDecision("L1", primary_sat, False, "主序列发起执行")

        # 2. L2：启用随规划同步产出的备份候选（仅检查几何可达与已知失败集）
        if (
            backup_sat is not None
            and backup_sat >= 0
            and backup_sat != primary_sat
            and backup_sat not in blocked
            and _geo_reachable(backup_sat)
        ):
            self.level_ticks["L2"] += 1
            return FallbackDecision("L2", backup_sat, False, "主序列受阻，立即启用 L2 备份候选")

        # 3. L3：保持当前星（仅依赖当前服务星自身因果状态，接受降质以维持连续服务）
        curr_ok = (
            curr_sat >= 0
            and _geo_reachable(curr_sat)
            and not env.link_outage_raw[tick, curr_sat]
        )
        if curr_ok:
            if env.is_link_degraded(tick, curr_sat):
                self.level_ticks["L4"] += 1
                return FallbackDecision("L4", curr_sat, True, "保持当前星并启用 L4 业务降级保关键信令")
            self.level_ticks["L3"] += 1
            return FallbackDecision("L3", curr_sat, False, "主备不可靠，L3 保持当前星等待重规划")

        # 4. L4：极端场景——所有优选均受阻，排除已知失败星后选取当下仰角最高的可达星并强制 L4 业务降级
        vis = np.where((env.orbit.elevation_deg[tick] >= env.min_elev_deg) & env.orbit.gw_reachable[tick])[0]
        if len(vis) > 0:
            exclude = set(blocked)
            if curr_sat >= 0 and env.link_outage_raw[tick, curr_sat]:
                exclude.add(curr_sat)
            filtered = [int(s) for s in vis if int(s) not in exclude]
            pool = filtered if filtered else [int(s) for s in vis]
            best_emergency = max(pool, key=lambda s: float(env.orbit.elevation_deg[tick, s]))
        else:
            best_emergency = primary_sat if primary_sat >= 0 else curr_sat

        self.level_ticks["L4"] += 1
        return FallbackDecision("L4", best_emergency, True, "极端故障兜底：紧急切至可达星并启用 L4 业务降级")
