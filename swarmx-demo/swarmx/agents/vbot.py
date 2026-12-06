"""vbot（维他动力）adapter。

mock=True ：模拟巡检/移动/载货，用于在 S100 上验证编排逻辑。
mock=False：在 _connect() 初始化 vbot SDK，在 _real_* 里映射真实调用。

⚠️ vbot SDK 的接口名字与传输方式（DDS / HTTP / 串口）以你手上的版本为准。
本文件不猜协议，只固定「被协调方」需要的四个语义动作。
"""
from __future__ import annotations

import time
from typing import Any

from ..agent import Agent
from ..protocol import StepResult

_MOCK_COST = {
    "scan_zone": 1.5,
    "go_to": 2.2,
    "load_cargo": 1.0,
    "return_home": 1.8,
    "stop": 0.2,
}


class VbotAgent(Agent):
    name = "vbot"
    role = "四足/轮式机器人：巡检、接货、运输"
    capabilities = ("scan_zone", "go_to", "load_cargo", "return_home", "stop")

    def _connect(self) -> None:
        """真实 SDK 初始化。按 vbot SDK 的实际形态填写：

        - 若是 DDS/ROS2 接口：初始化 participant 或 rclpy 节点
        - 若是 HTTP 接口：self._base = SDK 服务地址
        - 若是串口：打开 self.config["port"]
        """
        raise NotImplementedError(
            "vbot 未接入：请在 VbotAgent._connect() 里初始化你的 vbot SDK，"
            "再补全下方 _real_* 方法。"
        )

    def _do(self, action: str, **args: Any) -> StepResult:
        if self.mock:
            return self._mock(action, **args)
        return self._real(action, **args)

    # ---- 模拟实现 -------------------------------------------------
    def _mock(self, action: str, **args: Any) -> StepResult:
        time.sleep(_MOCK_COST.get(action, 0.5))
        if action == "scan_zone":
            zone = args.get("zone", "unknown")
            # 模拟巡检结论：物料区发现目标，给出一个位姿
            return StepResult.success(
                f"{zone} 巡检完成，发现 1 个目标",
                zone=zone,
                found=True,
                pose={"x": 2.4, "y": -0.8, "yaw": 0.0},
            )
        if action == "go_to":
            target = args.get("target", "unknown")
            return StepResult.success(f"已抵达 {target}", target=target)
        if action == "load_cargo":
            return StepResult.success("货物已固定", confirmed=args.get("confirmed", False))
        if action == "stop":
            return StepResult.success("已驻停")
        return StepResult.success(f"{action} 完成")

    # ---- 真实实现（待填写） ---------------------------------------
    def _real(self, action: str, **args: Any) -> StepResult:
        handler = getattr(self, f"_real_{action}", None)
        if handler is None:
            return StepResult.failure(f"vbot 未实现真实动作: {action}")
        return handler(**args)

    def _real_scan_zone(self, zone: str = "", **_: Any) -> StepResult:
        raise NotImplementedError(f"调用 vbot 巡检接口扫描 {zone}，返回检测结果与位姿")

    def _real_go_to(self, target: str = "", **_: Any) -> StepResult:
        raise NotImplementedError(f"调用 vbot 导航接口前往 {target}")

    def _real_load_cargo(self, confirmed: bool = False, **_: Any) -> StepResult:
        raise NotImplementedError("调用 vbot 载货接口（锁扣/货架）")

    def _real_return_home(self, **_: Any) -> StepResult:
        raise NotImplementedError("调用 vbot 返航接口")

    def _real_stop(self, **_: Any) -> StepResult:
        raise NotImplementedError("调用 vbot 驻停接口")

    def abort(self) -> None:
        self.aborted = True
        if not self.mock and getattr(self, "_client", None) is not None:
            try:
                self._real_stop()
            except Exception:
                pass