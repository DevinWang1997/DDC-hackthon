"""Agent 抽象：把 G1 / vbot / 机械手 / 感知 统一成同一个可调度对象。

编排器只认这个接口，因此换机器人、换 SDK 都不动编排逻辑。
"""
from __future__ import annotations

import logging
from typing import Any, Dict, Iterable

from .protocol import StepResult

log = logging.getLogger("swarmx.agent")


class Agent:
    """所有被协调实体的基类。

    子类只需要实现 _do(): 收到 action 名字和参数，返回 StepResult。
    mock=True 时走模拟实现；mock=False 时走真实 SDK。
    """

    name = "agent"
    role = ""
    capabilities: Iterable[str] = ()

    def __init__(self, config: Dict[str, Any] | None = None, mock: bool = True):
        self.config = dict(config or {})
        self.mock = mock
        self.aborted = False
        self._connected = False

    # ---- 生命周期 -------------------------------------------------
    def available(self) -> bool:
        """真实模式下用于探测 SDK / 连接是否就绪。"""
        return True

    def _connect(self) -> None:
        """真实 SDK 初始化入口。子类覆盖。"""
        self._connected = True

    def ensure_ready(self) -> None:
        if self.mock or self._connected:
            return
        self._connect()

    # ---- 调度 -----------------------------------------------------
    def dispatch(self, action: str, **args: Any) -> StepResult:
        if self.aborted:
            return StepResult.failure(f"{self.name} 已处于 abort 状态，拒绝执行 {action}")
        if action not in self.capabilities:
            return StepResult.failure(
                f"{self.name} 不支持动作 {action}；已声明: {sorted(self.capabilities)}"
            )
        log.info("[%s] -> %s %s", self.name, action, args if args else "")
        try:
            result = self._do(action, **args)
        except Exception as exc:  # 适配层异常不该炸掉整个编排
            log.exception("[%s] %s 抛异常", self.name, action)
            return StepResult.failure(f"{type(exc).__name__}: {exc}")
        log.info("[%s] <- %s ok=%s %s", self.name, action, result.ok, result.detail)
        return result

    def _do(self, action: str, **args: Any) -> StepResult:
        raise NotImplementedError

    def abort(self) -> None:
        """安全收尾：停止运动、松开夹爪等。子类覆盖。"""
        self.aborted = True

    def __repr__(self) -> str:
        return f"<{type(self).__name__} name={self.name} mock={self.mock}>"