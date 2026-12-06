"""任务规划：把一次协作目标拆成带依赖的步骤。

默认规则规划（rule），不需要任何外部服务。
设置环境变量 SWARMX_PLANNER=llm 时走大模型规划钩子：
板端可接 hobot_llamacpp 或任意 OpenAI 兼容 HTTP 接口，由调用方注入 llm_fn。

约定：planner 只产出 Step 列表，执行/重试/超时/abort 全部交给 orchestrator。
"""
from __future__ import annotations

import json
import os
from typing import Any, Callable, Dict, List, Optional

from .protocol import Step, Task

STEP_FIELDS = {"id", "agent", "action", "args", "depends_on", "retries", "timeout"}


def _s(step_id: str, agent: str, action: str, deps: Optional[List[str]] = None, **kw: Any) -> Step:
    return Step(
        id=step_id,
        agent=agent,
        action=action,
        args=kw.pop("args", {}),
        depends_on=list(deps or []),
        retries=kw.pop("retries", 1),
        timeout=kw.pop("timeout", 30.0),
    )


def plan_fetch_handover(handover_point: str = "dock_b") -> Task:
    """内置 demo：取物 -> 交接。

    G1 走近物料、机械手抓取、走到交接点，vbot 到对面接货再运回。
    两条线在「交接」处汇合，体现三方协作与并行。
    """
    steps: List[Step] = [
        # 并行开局：vbot 去扫物料区，G1 站起来
        _s("vbot_scan", "vbot", "scan_zone", args={"zone": "material_a"}),
        _s("g1_stand", "g1", "stand_up"),
        # G1 走到物料点
        _s("g1_nav", "g1", "navigate_to", ["g1_stand"], args={"target": "material_a"}),
        # S100 视觉确认目标位姿
        _s("detect", "perception", "detect_object", ["vbot_scan"], args={"label": "box"}),
        # 手先张开，再抬臂到抓取位姿（两者可并行，都依赖 detect）
        _s("hand_open", "hand", "open", ["detect"]),
        _s("g1_arm", "g1", "arm_pose", ["g1_nav", "detect"], args={"pose": "grasp"}),
        # 抓取
        _s("grasp", "hand", "grasp", ["hand_open", "g1_arm"], args={"force": 0.6}),
        # 携带走到交接点；同时 vbot 也往交接点去（并行）
        _s("g1_carry", "g1", "navigate_to", ["grasp"], args={"target": handover_point}),
        _s("vbot_meet", "vbot", "go_to", ["vbot_scan"], args={"target": handover_point}),
        # 交接前视觉复核
        _s(
            "verify",
            "perception",
            "verify_handover",
            ["g1_carry", "vbot_meet"],
            args={"point": handover_point},
        ),
        # 放货到 vbot 背上
        _s("release", "hand", "release", ["verify"]),
        _s("vbot_load", "vbot", "load_cargo", ["release"], args={"confirmed": True}),
        # 收尾：vbot 运回，G1 坐下
        _s("vbot_home", "vbot", "return_home", ["vbot_load"]),
        _s("g1_home", "g1", "sit_down", ["release"]),
    ]
    return Task(name="fetch_and_handover", goal="G1 取物并交接给 vbot 运回", steps=steps)


def parse_steps(raw: str) -> List[Step]:
    """把 LLM 返回的 JSON 步骤列表解析成 Step，字段白名单校验。"""
    data = json.loads(raw)
    if isinstance(data, dict):
        data = data.get("steps", [])
    steps: List[Step] = []
    for item in data:
        unknown = set(item) - STEP_FIELDS
        if unknown:
            raise ValueError(f"步骤 {item.get('id')} 含未知字段: {sorted(unknown)}")
        steps.append(
            Step(
                id=item["id"],
                agent=item["agent"],
                action=item["action"],
                args=item.get("args", {}),
                depends_on=item.get("depends_on", []),
                retries=item.get("retries", 1),
                timeout=float(item.get("timeout", 30.0)),
            )
        )
    if not steps:
        raise ValueError("LLM 未产出任何步骤")
    return steps


def plan_with_llm(goal: str, llm_fn: Callable[[str], str]) -> Task:
    """大模型规划：llm_fn 接收 goal，返回 JSON 步骤列表字符串。

    板端可接 hobot_llamacpp，或 HTTP 调任意 OpenAI 兼容接口。
    """
    prompt = (
        "你是机器人协作编排器。可用 agent 与动作：\n"
        "g1: stand_up, sit_down, navigate_to, arm_pose, stop\n"
        "vbot: scan_zone, go_to, load_cargo, return_home, stop\n"
        "hand: open, grasp, release, close\n"
        "perception: detect_object, verify_handover\n"
        "只输出 JSON：{\"steps\":[{\"id\":..,\"agent\":..,\"action\":..,"
        "\"args\":{..},\"depends_on\":[..],\"retries\":1,\"timeout\":30}]}\n"
        f"目标：{goal}"
    )
    return Task(name="llm_plan", goal=goal, steps=parse_steps(llm_fn(prompt)))


def make_plan(goal: str, planner: str = "rule", llm_fn: Optional[Callable[[str], str]] = None) -> Task:
    mode = planner or os.environ.get("SWARMX_PLANNER", "rule")
    if mode == "llm":
        if llm_fn is None:
            raise ValueError("planner=llm 需要传入 llm_fn")
        return plan_with_llm(goal, llm_fn)
    return plan_fetch_handover()