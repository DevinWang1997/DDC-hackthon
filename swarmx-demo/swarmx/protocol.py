"""SwarmX 三方协作 demo —— 基础协议类型。

只依赖 Python 标准库，保证在 RDK S100 板端直接可跑。
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional


class Status(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCESS = "success"
    FAILED = "failed"
    SKIPPED = "skipped"


@dataclass
class StepResult:
    """单步执行结果。"""

    ok: bool
    detail: str = ""
    data: Dict[str, Any] = field(default_factory=dict)
    elapsed: float = 0.0
    attempts: int = 1

    @classmethod
    def success(cls, detail: str = "", **data: Any) -> "StepResult":
        return cls(ok=True, detail=detail, data=dict(data))

    @classmethod
    def failure(cls, detail: str, **data: Any) -> "StepResult":
        return cls(ok=False, detail=detail, data=dict(data))


@dataclass
class Step:
    """编排单元：某个 agent 的一个动作。"""

    id: str
    agent: str
    action: str
    args: Dict[str, Any] = field(default_factory=dict)
    depends_on: List[str] = field(default_factory=list)
    retries: int = 1
    timeout: float = 30.0
    status: Status = Status.PENDING
    result: Optional[StepResult] = None
    started_at: Optional[float] = None
    finished_at: Optional[float] = None

    @property
    def elapsed(self) -> float:
        if self.started_at is None:
            return 0.0
        end = self.finished_at if self.finished_at is not None else time.time()
        return round(end - self.started_at, 3)


@dataclass
class Task:
    """一次完整协作任务。"""

    name: str
    goal: str
    steps: List[Step] = field(default_factory=list)

    def by_id(self, step_id: str) -> Step:
        for step in self.steps:
            if step.id == step_id:
                return step
        raise KeyError(step_id)

    @property
    def ok(self) -> bool:
        return all(s.status == Status.SUCCESS for s in self.steps)