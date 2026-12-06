"""宇树 G1 adapter。

mock=True ：模拟动作耗时并返回成功，用于在 S100 上验证编排逻辑。
mock=False：在 _connect() 初始化 unitree_sdk2py，在 _real() 分支调用真实接口。

⚠️ 真实调用的函数签名以你手上的 unitree_sdk2py 版本为准。
本文件不猜参数、不伪造调用，只留出明确的填写点。
"""
from __future__ import annotations

import time
from typing import Any

from ..agent import Agent
from ..protocol import StepResult

# 各动作的模拟耗时（秒），让 demo 时间线看起来接近真机节奏
_MOCK_COST = {
    "stand_up": 1.2,
    "sit_down": 1.0,
    "navigate_to": 2.0,
    "arm_pose": 0.8,
    "stop": 0.2,
}


class G1Agent(Agent):
    name = "g1"
    role = "人形机器人：移动、搬运、交接"
    capabilities = ("stand_up", "sit_down", "navigate_to", "arm_pose", "stop")

    def _connect(self) -> None:
        """真实 SDK 初始化。以下为参考结构，请按你的 SDK 版本改写。

        from unitree_sdk2py.core.channel import ChannelFactoryInitialize
        from unitree_sdk2py.g1.loco.g1_loco_client import LocoClient

        ChannelFactoryInitialize(0, self.config.get("iface", "eth0"))
        self._client = LocoClient()
        self._client.SetTimeout(10.0)
        self._client.Init()
        """
        raise NotImplementedError(
            "G1 未接入：请在 G1Agent._connect() 里初始化你的 unitree_sdk2py 客户端，"
            "再补全下方 _real_* 方法。"
        )

    def _do(self, action: str, **args: Any) -> StepResult:
        if self.mock:
            return self._mock(action, **args)
        return self._real(action, **args)

    # ---- 模拟实现 -------------------------------------------------
    def _mock(self, action: str, **args: Any) -> StepResult:
        time.sleep(_MOCK_COST.get(action, 0.5))
        if action == "navigate_to":
            target = args.get("target", "unknown")
            return StepResult.success(f"已到达 {target}", target=target)
        if action == "arm_pose":
            return StepResult.success(f"手臂到位 {args.get('pose')}", pose=args.get("pose"))
        if action == "stop":
            return StepResult.success("已急停")
        return StepResult.success(f"{action} 完成")

    # ---- 真实实现（待填写） ---------------------------------------
    def _real(self, action: str, **args: Any) -> StepResult:
        handler = getattr(self, f"_real_{action}", None)
        if handler is None:
            return StepResult.failure(f"G1 未实现真实动作: {action}")
        return handler(**args)

    def _real_stand_up(self, **_: Any) -> StepResult:
        raise NotImplementedError("调用 G1 站立接口（高层 Locomotion 客户端）")

    def _real_sit_down(self, **_: Any) -> StepResult:
        raise NotImplementedError("调用 G1 坐下接口")

    def _real_navigate_to(self, target: str = "", **_: Any) -> StepResult:
        raise NotImplementedError(f"调用 G1 移动接口前往 {target}（速度/位姿指令）")

    def _real_arm_pose(self, pose: str = "", **_: Any) -> StepResult:
        raise NotImplementedError(f"调用 G1 手臂动作接口切换到 {pose}")

    def _real_stop(self, **_: Any) -> StepResult:
        raise NotImplementedError("调用 G1 急停/阻尼接口")

    def abort(self) -> None:
        """失败收尾：安全停止。真实模式下应调用急停接口。"""
        self.aborted = True
        if not self.mock and getattr(self, "_client", None) is not None:
            try:
                self._real_stop()
            except Exception:
                pass