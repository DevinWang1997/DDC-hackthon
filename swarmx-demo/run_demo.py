#!/usr/bin/env python3
"""SwarmX 三方协作 demo 入口。

用法（板端 /userdata/rdkstudio/projects/swarmx-demo）：
  python3 run_demo.py                          # mock 跑通完整协作
  python3 run_demo.py --fault grasp            # grasp 前 1 次失败，演示重试
  python3 run_demo.py --fault grasp:9          # 持续失败，演示失败传播与安全收尾
  python3 run_demo.py --image /app/res/assets/bus.jpg        # 感知走真实 BPU 推理
  python3 tools/detect.py <img> --save out.jpg    # 单独跑检测并画框保存
  python3 run_demo.py --llm "把物料区的箱子搬到 dock_b"       # LLM 拆任务（需 llm 配置）
  python3 run_demo.py --json out.json          # 结构化报告
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parent))

from swarmx.agent import Agent
from swarmx.agents import G1Agent, HandAgent, PerceptionAgent, VbotAgent
from swarmx.orchestrator import Orchestrator
from swarmx.planner import make_plan, plan_fetch_handover
from swarmx.protocol import Status, StepResult, Task

T0 = time.time()


class FaultInject(Agent):
    """把指定动作的前 N 次调用强制失败，用于演示重试与失败传播。"""

    def __init__(self, inner: Agent, action: str, fail_times: int = 1):
        super().__init__(config=inner.config, mock=inner.mock)
        self.inner = inner
        self.name = inner.name
        self.capabilities = inner.capabilities
        self.fault_action = action
        self.remaining = fail_times

    def ensure_ready(self) -> None:
        self.inner.ensure_ready()

    def available(self) -> bool:
        return self.inner.available()

    def dispatch(self, action: str, **args: Any) -> StepResult:
        if action == self.fault_action and self.remaining > 0:
            self.remaining -= 1
            return StepResult.failure(f"注入故障：{action} 第 {self.remaining + 1} 次调用")
        return self.inner.dispatch(action, **args)

    def abort(self) -> None:
        self.inner.abort()


def _ts() -> str:
    return f"{time.time() - T0:6.2f}s"


def make_printer():
    def on_event(kind: str, **payload: Any) -> None:
        if kind == "task_start":
            task: Task = payload["task"]
            print(f"\n{_ts()}  ══ 任务开始：{task.name} —— {task.goal}")
            print(f"{_ts()}  ══ 共 {len(task.steps)} 步\n")
        elif kind == "step_start":
            s = payload["step"]
            print(f"{_ts()}  ▶  {s.agent:<11}{s.action:<16}[{s.id}]")
        elif kind == "step_done":
            s = payload["step"]
            mark = "✓" if s.status == Status.SUCCESS else "✗"
            detail = s.result.detail if s.result else ""
            print(
                f"{_ts()}  {mark}  {s.agent:<11}{s.action:<16}[{s.id}]"
                f" {s.elapsed:>5.2f}s  {detail}"
            )
        elif kind == "step_retry":
            s = payload["step"]
            print(f"{_ts()}  ↻  重试 {s.id}：{payload.get('detail')}")
        elif kind == "step_skipped":
            s = payload["step"]
            print(f"{_ts()}  —  跳过 {s.agent:<11}{s.action:<16}[{s.id}]")
        elif kind == "task_abort":
            print(f"\n{_ts()}  ⚠  任务失败，已触发安全收尾（停止运动 / 释放夹爪）")
        elif kind == "task_done":
            task: Task = payload["task"]
            print(f"\n{_ts()}  ══ 任务结束：{'成功' if task.ok else '失败'}，总耗时 {payload.get('total')}s")

    return on_event


def build_agents(config: Dict[str, Any], mock: bool, real_perception: bool = False) -> List[Agent]:
    return [
        G1Agent(config.get("g1"), mock=mock),
        VbotAgent(config.get("vbot"), mock=mock),
        HandAgent(config.get("hand"), mock=mock),
        PerceptionAgent(config.get("perception"), mock=mock and not real_perception),
    ]


def to_report(task: Task) -> Dict[str, Any]:
    return {
        "task": task.name,
        "goal": task.goal,
        "ok": task.ok,
        "steps": [
            {
                "id": s.id,
                "agent": s.agent,
                "action": s.action,
                "depends_on": s.depends_on,
                "status": s.status.value,
                "elapsed": s.elapsed,
                "attempts": s.result.attempts if s.result else 0,
                "detail": s.result.detail if s.result else "",
                "data": s.result.data if s.result else {},
            }
            for s in task.steps
        ],
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="SwarmX 三方协作 demo")
    ap.add_argument("--config", default=str(Path(__file__).with_name("config.json")))
    ap.add_argument("--real", action="store_true", help="接真机（需先补全 adapter）")
    ap.add_argument("--image", default="", help="图片路径：感知走真实 BPU 推理，其余仍 mock")
    ap.add_argument("--llm", default="", metavar="GOAL", help="用 LLM 拆解该目标为步骤（需 llm 配置）")
    ap.add_argument("--fault", default="", help="注入故障，格式 gesture 或 action:times")
    ap.add_argument("--json", default="", help="把结构化报告写到指定路径")
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.WARNING,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )

    config: Dict[str, Any] = {}
    cfg_path = Path(args.config)
    if cfg_path.exists():
        config = json.loads(cfg_path.read_text(encoding="utf-8"))

    mock = not args.real
    real_perception = bool(args.image)
    if real_perception:
        config.setdefault("perception", {})["image_path"] = args.image

    agents = build_agents(config, mock=mock, real_perception=real_perception)

    if args.fault:
        action, _, times = args.fault.partition(":")
        n = int(times) if times.isdigit() else 1
        for i, agent in enumerate(agents):
            if action in agent.capabilities:
                agents[i] = FaultInject(agent, action, n)
                print(f"（故障注入：{agent.name}.{action} 前 {n} 次失败）")
                break
        else:
            print(f"（警告：没有 agent 声明动作 {action}，忽略故障注入）")

    # ---- 任务规划：LLM 或规则 -------------------------------------
    if args.llm:
        llm_cfg = config.get("llm") or {}
        if not (llm_cfg.get("base_url") or llm_cfg.get("base_url_env")):
            print("（警告：config.llm.base_url 未配置，回退规则规划）")
            task = plan_fetch_handover()
        else:
            from swarmx.llm import make_llm_fn

            try:
                task = make_plan(args.llm, planner="llm", llm_fn=make_llm_fn(llm_cfg))
                print(f"（LLM 规划：{len(task.steps)} 步）")
            except Exception as exc:
                print(f"（警告：LLM 规划失败 {type(exc).__name__}: {exc}，回退规则规划）")
                task = plan_fetch_handover(handover_point=config.get("handover_point", "dock_b"))
    else:
        task = plan_fetch_handover(handover_point=config.get("handover_point", "dock_b"))

    orch_cfg = config.get("orchestrator", {})
    orch = Orchestrator(
        agents,
        on_event=make_printer(),
        max_workers=orch_cfg.get("max_workers", 8),
        retry_backoff=orch_cfg.get("retry_backoff", 0.3),
    )
    orch.run(task)

    if args.json:
        out = Path(args.json)
        out.write_text(
            json.dumps(to_report(task), ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"\n报告已写入 {out}")

    return 0 if task.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())