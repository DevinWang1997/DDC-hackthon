"""DAG 编排器：按依赖关系并行调度多个 agent 的动作，处理重试、超时与失败传播。

设计要点：
- 依赖全部成功的步骤才进入就绪集；同一批就绪步骤并发执行。
- 任一步骤最终失败，其下游全部标记 SKIPPED（**沿依赖链闭包传播**，不止一层）。
- 每个步骤有独立超时与重试次数；超时只放弃等待，不阻塞其它分支。
"""
from __future__ import annotations

import logging
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from concurrent.futures import TimeoutError as FutureTimeout
from typing import Any, Callable, Dict, Iterable, Optional

from .agent import Agent
from .protocol import Status, Step, StepResult, Task

log = logging.getLogger("swarmx.orchestrator")


class Orchestrator:
    def __init__(
        self,
        agents: Iterable[Agent],
        on_event: Optional[Callable[..., None]] = None,
        max_workers: int = 8,
        retry_backoff: float = 0.5,
    ):
        self.agents: Dict[str, Agent] = {a.name: a for a in agents}
        self.on_event = on_event or (lambda *a, **k: None)
        self.max_workers = max_workers
        self.retry_backoff = retry_backoff

    # ---- 对外入口 -------------------------------------------------
    def run(self, task: Task) -> Task:
        pending: Dict[str, Step] = {s.id: s for s in task.steps}
        finished: Dict[str, Step] = {}
        wall_start = time.time()
        self._emit("task_start", task=task)

        while pending:
            # 1) 失败传播（闭包）：反复扫描，直到没有新的跳过产生。
            #    只扫一遍会漏掉「A 失败 -> B 跳过 -> 依赖 B 的 C 仍在就绪集」这类传递依赖。
            self._propagate_skips(pending, finished)
            if not pending:
                break

            # 2) 就绪步骤并行执行
            ready = [s for s in pending.values() if all(d in finished for d in s.depends_on)]
            if not ready:
                missing = {
                    s.id: [d for d in s.depends_on if d not in finished] for s in pending.values()
                }
                raise RuntimeError(f"依赖图存在环或缺失依赖: {missing}")

            with ThreadPoolExecutor(max_workers=min(self.max_workers, len(ready))) as pool:
                futures = {pool.submit(self._execute, s): s for s in ready}
                for fut in as_completed(futures):
                    step = futures[fut]
                    try:
                        step.result = fut.result()
                    except Exception as exc:  # 编排层自身异常也要落到步骤上
                        step.result = StepResult.failure(
                            f"编排层异常: {type(exc).__name__}: {exc}"
                        )
                    step.status = Status.SUCCESS if step.result.ok else Status.FAILED
                    step.finished_at = time.time()
                    finished[step.id] = step
                    pending.pop(step.id, None)
                    self._emit("step_done", step=step)

        total = round(time.time() - wall_start, 3)
        if not task.ok:
            log.warning("任务失败，触发安全收尾（abort 全部 agent）")
            for agent in self.agents.values():
                try:
                    agent.abort()
                except Exception:
                    log.exception("agent %s abort 失败", agent.name)
            self._emit("task_abort", task=task)
        self._emit("task_done", task=task, total=total)
        return task

    def _propagate_skips(self, pending: Dict[str, Step], finished: Dict[str, Step]) -> None:
        """把上游未成功的步骤反复标记为 SKIPPED，直到依赖链上不再有新变化。"""
        changed = True
        while changed:
            changed = False
            blocked = [
                s
                for s in pending.values()
                if any(
                    d in finished and finished[d].status != Status.SUCCESS
                    for d in s.depends_on
                )
            ]
            for step in blocked:
                step.status = Status.SKIPPED
                step.result = StepResult.failure("上游步骤未成功，跳过")
                step.finished_at = time.time()
                finished[step.id] = step
                pending.pop(step.id, None)
                self._emit("step_skipped", step=step)
                changed = True

    # ---- 单步执行 -------------------------------------------------
    def _execute(self, step: Step) -> StepResult:
        agent = self.agents.get(step.agent)
        if agent is None:
            return StepResult.failure(f"未注册 agent: {step.agent}")
        try:
            agent.ensure_ready()
        except Exception as exc:
            return StepResult.failure(f"agent {step.agent} 初始化失败: {type(exc).__name__}: {exc}")
        if not agent.available():
            return StepResult.failure(f"agent {step.agent} 不可用（连接/SDK 未就绪）")

        step.status = Status.RUNNING
        step.started_at = time.time()
        self._emit("step_start", step=step)

        last = StepResult.failure("未执行")
        for attempt in range(1, step.retries + 2):
            last = self._run_once(agent, step)
            last.attempts = attempt
            if last.ok:
                break
            if attempt <= step.retries:
                log.warning(
                    "步骤 %s 第 %d 次失败，%.1fs 后重试: %s",
                    step.id,
                    attempt,
                    self.retry_backoff * attempt,
                    last.detail,
                )
                self._emit("step_retry", step=step, detail=last.detail)
                time.sleep(self.retry_backoff * attempt)
        last.elapsed = round(time.time() - step.started_at, 3)
        return last

    def _run_once(self, agent: Agent, step: Step) -> StepResult:
        pool = ThreadPoolExecutor(max_workers=1)
        fut = pool.submit(agent.dispatch, step.action, **step.args)
        try:
            return fut.result(timeout=step.timeout)
        except FutureTimeout:
            return StepResult.failure(f"超时 {step.timeout}s，已放弃等待")
        except Exception as exc:
            return StepResult.failure(f"{type(exc).__name__}: {exc}")
        finally:
            pool.shutdown(wait=False)

    # ---- 事件 -----------------------------------------------------
    def _emit(self, kind: str, **payload: Any) -> None:
        try:
            self.on_event(kind, **payload)
        except Exception:
            log.exception("事件回调失败: %s", kind)