"""编排器行为测试：依赖顺序、并行、重试、失败传播、未知 agent。

纯标准库 unittest，板上直接跑：
    python3 -m unittest discover -s tests -v
"""
from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from swarmx.agent import Agent
from swarmx.orchestrator import Orchestrator
from swarmx.protocol import Status, Step, StepResult, Task


class FakeAgent(Agent):
    def __init__(self, name: str, delay: float = 0.05, fail_times: int = 0):
        super().__init__(mock=True)
        self.name = name
        self.capabilities = ("work", "stop")
        self.delay = delay
        self.fail_times = fail_times
        self.calls = 0
        self.first_start = None
        self.last_end = None
        self.aborted = False

    def _do(self, action: str, **args):
        self.calls += 1
        if self.first_start is None:
            self.first_start = time.time()
        if self.delay:
            time.sleep(self.delay)
        self.last_end = time.time()
        if self.calls <= self.fail_times:
            return StepResult.failure(f"{self.name} 模拟失败")
        return StepResult.success(f"{self.name} ok")

    def abort(self) -> None:
        self.aborted = True


def make_orch(agents, backoff=0.0):
    return Orchestrator(agents, retry_backoff=backoff)


def step(sid, agent, deps=None, retries=1):
    return Step(id=sid, agent=agent, action="work", depends_on=list(deps or []), retries=retries)


class OrchestratorTest(unittest.TestCase):
    def test_dependency_order(self):
        a, b = FakeAgent("a"), FakeAgent("b")
        task = Task("t", "g", [step("s2", "b", ["s1"]), step("s1", "a")])
        make_orch([a, b]).run(task)
        self.assertEqual(task.by_id("s1").status, Status.SUCCESS)
        self.assertEqual(task.by_id("s2").status, Status.SUCCESS)
        self.assertLessEqual(a.last_end, b.first_start + 1e-6, "b 必须在 a 完成后才开始")

    def test_independent_steps_run_in_parallel(self):
        a, b = FakeAgent("a", delay=0.25), FakeAgent("b", delay=0.25)
        task = Task("t", "g", [step("s1", "a"), step("s2", "b")])
        start = time.time()
        make_orch([a, b]).run(task)
        elapsed = time.time() - start
        self.assertLess(elapsed, 0.45, f"两个独立步骤应并行，实际 {elapsed:.2f}s")

    def test_retry_then_success(self):
        a = FakeAgent("a", fail_times=1)
        task = Task("t", "g", [step("s1", "a", retries=1)])
        make_orch([a]).run(task)
        s = task.by_id("s1")
        self.assertEqual(s.status, Status.SUCCESS)
        self.assertEqual(s.result.attempts, 2)
        self.assertEqual(a.calls, 2)

    def test_failure_propagates_to_downstream(self):
        a = FakeAgent("a", fail_times=99)
        b = FakeAgent("b")
        task = Task("t", "g", [step("s1", "a", retries=0), step("s2", "b", ["s1"])])
        make_orch([a, b]).run(task)
        self.assertEqual(task.by_id("s1").status, Status.FAILED)
        self.assertEqual(task.by_id("s2").status, Status.SKIPPED)
        self.assertEqual(b.calls, 0, "下游步骤不能执行")
        self.assertTrue(a.aborted and b.aborted, "失败后所有 agent 都要安全收尾")

    def test_failure_propagates_transitively(self):
        """回归测试：失败必须沿依赖链闭包传播，不能只跳一层。

        s1 失败 -> s2 跳过 -> s3（只依赖 s2）也必须跳过。
        早期实现只扫一遍 blocked，导致 s3 反而进入就绪集被执行。
        """
        a = FakeAgent("a", fail_times=99)
        b, c = FakeAgent("b"), FakeAgent("c")
        task = Task(
            "t",
            "g",
            [
                step("s1", "a", retries=0),
                step("s2", "b", ["s1"]),
                step("s3", "c", ["s2"]),
            ],
        )
        make_orch([a, b, c]).run(task)
        self.assertEqual(task.by_id("s1").status, Status.FAILED)
        self.assertEqual(task.by_id("s2").status, Status.SKIPPED)
        self.assertEqual(task.by_id("s3").status, Status.SKIPPED, "第二层下游也必须跳过")
        self.assertEqual(b.calls + c.calls, 0, "被跳过的链路不能产生任何调用")

    def test_failure_propagates_across_join_point(self):
        """汇合点：任一上游失败，汇合步骤就必须跳过。"""
        a = FakeAgent("a", fail_times=99)
        b = FakeAgent("b")
        c = FakeAgent("c")
        task = Task(
            "t",
            "g",
            [
                step("s1", "a", retries=0),
                step("s2", "b"),
                step("join", "c", ["s1", "s2"]),
            ],
        )
        make_orch([a, b, c]).run(task)
        self.assertEqual(task.by_id("s2").status, Status.SUCCESS)
        self.assertEqual(task.by_id("join").status, Status.SKIPPED)
        self.assertEqual(c.calls, 0)

    def test_unknown_agent_fails_step(self):
        task = Task("t", "g", [step("s1", "ghost")])
        make_orch([]).run(task)
        s = task.by_id("s1")
        self.assertEqual(s.status, Status.FAILED)
        self.assertIn("未注册 agent", s.result.detail)

    def test_cycle_detection(self):
        a = FakeAgent("a")
        task = Task("t", "g", [step("s1", "a", ["s2"]), step("s2", "a", ["s1"])])
        with self.assertRaises(RuntimeError):
            make_orch([a]).run(task)


if __name__ == "__main__":
    unittest.main(verbosity=2)