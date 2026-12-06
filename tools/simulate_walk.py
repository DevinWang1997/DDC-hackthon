#!/usr/bin/env python3
"""不接机器狗，在电脑上检验 vbot_walk.py 的方向修正逻辑。

模拟一只会走偏的狗：向前走时方向持续偏转，原地转向每次都少转或多转一点。
对几种偏转程度分别运行整条路线，报告最后离出发点多远、用了多少个动作，
并列出同样条件下不修正方向时会偏多远。

用法（在电脑上）：python3 tools/simulate_walk.py
"""

import contextlib
import importlib.util
import io
import math
import os

SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "robo_dog", "vbot_walk.py")


def load_script():
    spec = importlib.util.spec_from_file_location("vbot_walk", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeDog:
    """一只会走偏的机器狗。位置和朝向只在模拟里有意义。"""

    def __init__(self, drift_rad_per_m, turn_error):
        self.x = self.y = self.yaw = 0.0
        self.drift = drift_rad_per_m
        self.turn_error = turn_error
        self.actions = 0

    def pose(self):
        return self.x, self.y, self.yaw

    def move_forward(self, distance):
        self.actions += 1
        for _ in range(20):
            self.yaw += self.drift * distance / 20
            self.x += math.cos(self.yaw) * distance / 20
            self.y += math.sin(self.yaw) * distance / 20

    def rotate(self, angle):
        self.actions += 1
        self.yaw += angle * (1 + self.turn_error)


def offset_from_start(dog):
    return math.hypot(dog.x, dog.y)


def run_case(module, drift, turn_error):
    plain = FakeDog(drift, turn_error)
    plain.move_forward(1.0)
    plain.rotate(math.pi)
    plain.move_forward(1.0)

    dog = FakeDog(drift, turn_error)
    module.read_pose, module.rotate, module.move_forward = dog.pose, dog.rotate, dog.move_forward
    failure = None
    with contextlib.redirect_stdout(io.StringIO()):
        try:
            module.walk_route(1.0)
        except RuntimeError as error:
            failure = str(error)
    return offset_from_start(plain), offset_from_start(dog), dog.actions, failure


def main():
    module = load_script()
    print("走偏程度        转向误差    不修正时偏离    修正后偏离      动作数")
    worst = 0.0
    for drift_deg in (0, 6, 15, 30):
        for turn_error in (0.0, 0.15, -0.15):
            plain, corrected, actions, failure = run_case(
                module, math.radians(drift_deg), turn_error)
            worst = max(worst, corrected)
            result = "失败：" + failure if failure else "%.1f 厘米" % (corrected * 100)
            print("%5d 度/米      %+5.2f      %6.1f 厘米    %-12s  %4d" % (
                drift_deg, turn_error, plain * 100, result, actions))

    limit = module.ARRIVE_TOLERANCE_M + 0.02
    if worst > limit:
        print("\n没有通过：修正后仍偏离 %.1f 厘米，超过了 %.0f 厘米" % (worst * 100, limit * 100))
        return 1
    print("\n通过：各种走偏程度下，修正后都回到了出发点 %.0f 厘米以内" % (limit * 100))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
