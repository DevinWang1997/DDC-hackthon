"""机械手（夹爪 / 灵巧手）adapter。

mock=True ：模拟开合，用于在 S100 上验证编排逻辑。
mock=False：在 _connect() 打开串口/CAN 或 SDK，在 _real_* 里下发真实指令。

⚠️ 机械手型号与协议差异很大（Modbus-RTU / CAN / 厂商 SDK / 宇树 Dex 手）。
glove 只固定「张开 -> 抓取 -> 释放 -> 闭合」四个语义动作，协议层你自己填。
"""
from __future__ import annotations

import time
from typing import Any

from ..agent import Agent
from ..protocol import StepResult

_MOCK_COST = {"open": 0.5, "grasp": 0.9, "release": 0.5, "close": 0.4}


class HandAgent(Agent):
    name = "hand"
    role = "机械手/夹爪：抓取与释放"
    capabilities = ("open", "grasp", "release", "close")

    def _connect(self) -> None:
        """真实初始化。按你的机械手协议填写：

        - Modbus-RTU：serial.Serial(port, baudrate, timeout=0.5)
        - CAN：socketcan 打开 can0 并配置仲裁 ID
        - 厂商 SDK：实例化对应 client
        """
        raise NotImplementedError(
            "机械手未接入：请在 HandAgent._connect() 里打开串口/CAN 或初始化厂商 SDK，"
            "再补全下方 _real_* 方法。"
        )

    def _do(self, action: str, **args: Any) -> StepResult:
        if self.mock:
            return self._mock(action, **args)
        return self._real(action, **args)

    # ---- 模拟实现 -------------------------------------------------
    def _mock(self, action: str, **args: Any) -> StepResult:
        time.sleep(_MOCK_COST.get(action, 0.5))
        if action == "grasp":
            force = args.get("force", 0.5)
            # 模拟抓空：力反馈异常时失败，用来演示重试/失败传播
            if force <= 0:
                return StepResult.failure("抓取力为 0，未夹紧")
            return StepResult.success(f"已夹紧（力 {force}）", force=force)
        return StepResult.success(f"{action} 完成")

    # ---- 真实实现（待填写） ---------------------------------------
    def _real(self, action: str, **args: Any) -> StepResult:
        handler = getattr(self, f"_real_{action}", None)
        if handler is None:
            return StepResult.failure(f"机械手未实现真实动作: {action}")
        return handler(**args)

    def _real_open(self, **_: Any) -> StepResult:
        raise NotImplementedError("下发张开指令")

    def _real_grasp(self, force: float = 0.5, **_: Any) -> StepResult:
        raise NotImplementedError(f"下发抓取指令，目标力 {force}")

    def _real_release(self, **_: Any) -> StepResult:
        raise NotImplementedError("下发释放指令")

    def _real_close(self, **_: Any) -> StepResult:
        raise NotImplementedError("下发达闭合指令")

    def abort(self) -> None:
        """失败收尾：务必释放，避免夹持中搬运。"""
        self.aborted = True
        if not self.mock and getattr(self, "_client", None) is not None:
            try:
                self._real_release()
            except Exception:
                pass