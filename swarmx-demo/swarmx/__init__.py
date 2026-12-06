"""SwarmX：面向异构机器人的三方协作编排 demo。

S100 作为协调层，把宇树 G1、vbot（维他动力）、机械手与板端视觉
统一成同一批可调度 Agent，用 DAG 编排完成一次「取物 -> 交接」任务。
"""

from .agent import Agent
from .orchestrator import Orchestrator
from .planner import make_plan, plan_fetch_handover, plan_with_llm
from .protocol import Status, Step, StepResult, Task

__version__ = "0.1.0"

__all__ = [
    "Agent",
    "Orchestrator",
    "Task",
    "Step",
    "StepResult",
    "Status",
    "make_plan",
    "plan_fetch_handover",
    "plan_with_llm",
]