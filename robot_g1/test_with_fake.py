#!/usr/bin/env python3
"""不接机器人，用假的对象检查 g1_actions.py 和 g1_interact.py 的流程。

不需要 SDK，也不需要 G1 和灵巧手，在 Mac 或 S100 上都能运行：
    python3 test_with_fake.py

它检查的是：计划的打印、--execute 的限制、动作前后的状态检查、需要放开手臂的动作
会不会自动放开、关键词的匹配、猜拳时报出的拳和灵巧手摆出的拳是否一致。
它不能说明这些动作在真机器人上是什么样子。
"""
import contextlib
import io
import os
import sys
import time
import types

HERE = os.path.dirname(os.path.abspath(__file__))
os.environ.setdefault("G1_WALK_DIR", os.path.join(HERE, "..", "robo_dog"))   # g1_walk.py 在 robo_dog 里
sys.path.insert(0, HERE)

import g1_actions      # noqa: E402
import g1_common       # noqa: E402
import g1_interact     # noqa: E402


# ---- 假的对象 ------------------------------------------------------------------------
class FakeLow:
    """假装是 rt/lowstate 的订阅：35 个电机的位置，单位弧度。"""

    def __init__(self):
        self.positions = [0.0] * 35

    def latest(self):
        motors = [types.SimpleNamespace(q=q) for q in self.positions]
        imu = types.SimpleNamespace(rpy=[0.0, 0.0, 0.0])
        return types.SimpleNamespace(motor_state=motors, imu_state=imu)

    def wait(self, _timeout):
        return True

    def close(self):
        pass


class FakeLoco:
    def __init__(self, fsm):
        self.fsm = fsm

    def GetFsmId(self):
        return 0, self.fsm


class FakeArm:
    """执行动作时让 20 号电机动一下。

    需要放开手臂的动作，电机要等到放开手臂（99）才回到原位；其余动作做完就回到原位。
    """

    def __init__(self, low, fail_id=None, interrupt_on=None):
        self.low = low
        self.calls = []
        self.fail_id = fail_id
        self.interrupt_on = interrupt_on

    def ExecuteAction(self, action_id):
        self.calls.append(action_id)
        if action_id == self.interrupt_on:
            raise KeyboardInterrupt
        if action_id == self.fail_id:
            return 3203
        if action_id == 99:
            self.low.positions[20] = 0.0
            return 0
        holds = any(a["needs_release"] for a in g1_common.ACTIONS.values() if a["id"] == action_id)
        self.low.positions[20] = 1.5
        time.sleep(0.12)                 # 给监测线程留出读到变化的时间
        if not holds:
            self.low.positions[20] = 0.0
        return 0

    def GetActionList(self):
        return 0, ["blow_kiss", "both_hands_up"]


class FakeAudio:
    def __init__(self):
        self.said = []
        self.volume = 80
        self.lights = []

    def TtsMaker(self, text, _speaker_id):
        self.said.append(text)
        return 0

    def GetVolume(self):
        return 0, {"volume": self.volume}

    def SetVolume(self, volume):
        self.volume = volume
        return 0

    def LedControl(self, red, green, blue):
        self.lights.append((red, green, blue))
        return 0


STATE = {"connects": 0, "g1": None}
HAND = {"runs": [], "busy": False, "fail": False}


def fake_connect(_cls, _interface, _domain=0, _peer=None, _address=None):
    STATE["connects"] += 1
    return STATE["g1"]


def fake_run_hand(args, _timeout=60):
    HAND["runs"].append(list(args))
    return (1 if HAND["fail"] else 0), ""


def fake_start_hand(args):
    HAND["runs"].append(list(args))
    return object()


def fake_wait_hand(_process):
    return 0


def make_g1(fsm=802, **arm_options):
    low = FakeLow()
    arm = FakeArm(low, **arm_options)
    STATE["g1"] = g1_common.G1(g1_common.load_g1_walk(), FakeLoco(fsm), arm, low, FakeAudio())
    return STATE["g1"]


g1_common.G1.connect = classmethod(fake_connect)
for module in (g1_common, g1_actions, g1_interact):
    module.sleep = lambda seconds: None
for module in (g1_actions, g1_interact):
    module.countdown = lambda seconds=3: None
g1_interact.run_hand = fake_run_hand
g1_interact.start_hand = fake_start_hand
g1_interact.wait_hand = fake_wait_hand
g1_interact.hand_is_busy = lambda: HAND["busy"]


# ---- 检查 ----------------------------------------------------------------------------
RESULTS = []


def check(name, condition, detail=""):
    RESULTS.append(bool(condition))
    print(("通过  " if condition else "失败  ") + name + (f"    ← {detail}" if not condition else ""))


def run(function, *argv):
    """调用命令行入口，返回 (退出码, 打印的内容)。"""
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = function(list(argv))
    return code, out.getvalue()


def main():
    # 动作表和官方示例是否一致
    holds = {a["id"] for a in g1_common.ACTIONS.values() if a["needs_release"]}
    official = {27, 18, 19, 20, 21, 15, 24, 23, 22}
    check("动作表：需要放开手臂的动作和 SDK 官方示例一致", holds == official, f"{sorted(holds)}")
    check("动作表：编号和 SDK 一致", g1_common.ACTIONS["high_wave"]["id"] == 26
          and g1_common.ACTIONS["face_wave"]["id"] == 25 and g1_common.ACTIONS["shake_hand"]["id"] == 27)
    check("动作表：16 个动作的编号互不相同",
          len({a["id"] for a in g1_common.ACTIONS.values()}) == len(g1_common.ACTIONS))

    # g1_actions.py
    g1 = make_g1()
    arm, audio = g1.arm, g1.audio
    before = STATE["connects"]
    code, out = run(g1_actions.main, "list")
    check("list：不用连接机器人", code == 0 and STATE["connects"] == before and "high_wave" in out, out)

    code, out = run(g1_actions.main, "do", "high_five")
    check("do 不加 --execute：只打印计划，不发指令",
          code == 0 and arm.calls == [] and "加 --execute" in out and "放开手臂" in out, out)

    arm.calls.clear()
    code, out = run(g1_actions.main, "do", "high_five", "--execute")
    check("do high_five --execute：击掌后自动放开手臂",
          code == 0 and arm.calls == [18, 99] and "回到动作前的位置" in out, f"{arm.calls}\n{out}")

    arm.calls.clear()
    code, out = run(g1_actions.main, "do", "26", "--execute")
    check("do 26 --execute：按编号找到高位挥手，不放开手臂", code == 0 and arm.calls == [26], f"{arm.calls}")

    arm.calls.clear()
    code, out = run(g1_actions.main, "do", "high wave", "--execute")
    check("do “high wave”：按 SDK 英文名找到动作", code == 0 and arm.calls == [26], f"{arm.calls}")

    arm.calls.clear()
    code, out = run(g1_actions.main, "do", "clap", "--times", "2", "--execute")
    check("do clap --times 2：重复两次", code == 0 and arm.calls == [17, 17], f"{arm.calls}")

    arm.calls.clear()
    code, out = run(g1_actions.main, "do", "dance", "--execute")
    check("do dance：不认识的名称被拒绝", code == 2 and arm.calls == [] and "不认识" in out, out)

    g1 = make_g1(fsm=1)                       # 阻尼状态
    code, out = run(g1_actions.main, "do", "high_wave", "--execute")
    check("机器人处于阻尼状态：拒绝做动作", code == 3 and g1.arm.calls == [] and "拒绝执行" in out, out)

    g1 = make_g1()
    code, out = run(g1_actions.main, "say", "你好", "G1")
    check("say：说出一句话", code == 0 and g1.audio.said == ["你好 G1"], f"{g1.audio.said}")

    code, out = run(g1_actions.main, "volume", "--set", "90")
    code2, out2 = run(g1_actions.main, "volume")
    check("volume：设置后能读回", code == 0 and code2 == 0 and g1.audio.volume == 90 and "90" in out2, out2)

    code, out = run(g1_actions.main, "light", "0", "255", "0")
    check("light：设置灯带颜色", code == 0 and g1.audio.lights == [(0, 255, 0)], f"{g1.audio.lights}")

    code, out = run(g1_actions.main, "list", "--from-robot")
    check("list --from-robot：打印机器人报告的动作", code == 0 and "blow_kiss" in out, out)

    g1 = make_g1(fail_id=18)
    code, out = run(g1_actions.main, "do", "high_five", "--execute")
    check("动作返回错误：报告失败，不再放开手臂", code == 1 and g1.arm.calls == [18], f"{g1.arm.calls}")

    g1 = make_g1(interrupt_on=18)
    code, out = run(g1_actions.main, "do", "high_five", "--execute")
    check("动作中途按 Ctrl+C：放开手臂后退出",
          code == 130 and g1.arm.calls == [18, 99], f"{code} {g1.arm.calls}")

    # g1_interact.py
    before = STATE["connects"]
    code, out = run(g1_interact.main, "list")
    check("互动 list：不用连接机器人", code == 0 and STATE["connects"] == before and "rps" in out, out)

    g1 = make_g1()
    arm, audio = g1.arm, g1.audio
    HAND["runs"].clear()
    code, out = run(g1_interact.main, "react", "hello")
    check("react hello 不加 --execute：只打印计划",
          code == 0 and arm.calls == [] and audio.said == [] and HAND["runs"] == [], out)

    HAND["runs"].clear()
    code, out = run(g1_interact.main, "react", "hello", "--execute")
    check("react hello --execute：说话、挥手，同时让灵巧手打招呼",
          code == 0 and audio.said == ["大家好，我是G1！"] and arm.calls == [26]
          and HAND["runs"] == [["dexhand_hi.py", "--seconds", "10"]], f"{audio.said} {arm.calls} {HAND['runs']}")

    arm.calls.clear()
    code, out = run(g1_interact.main, "react", "love", "--execute")
    check("react love --execute：比心后放开手臂", code == 0 and arm.calls == [20, 99], f"{arm.calls}")

    HAND["runs"].clear()
    audio.said.clear()
    code, out = run(g1_interact.main, "react", "hello", "--execute", "--no-hand")
    check("--no-hand：不叫灵巧手", code == 0 and HAND["runs"] == [], f"{HAND['runs']}")

    HAND["runs"].clear()
    audio.said.clear()
    code, out = run(g1_interact.main, "react", "rps", "--execute")
    pose = [run for run in HAND["runs"] if run[:2] == ["dexhand_gesture.py", "pose"]]
    thrown = pose[0][2] if pose else None
    announced = [line for line in audio.said if line.startswith("机械手出了")]
    check("react rps --execute：报出的拳和灵巧手摆出的拳一致，最后张开手",
          code == 0 and len(pose) == 1 and thrown in g1_interact.THROWS
          and announced == [f"机械手出了{g1_interact.THROWS[thrown]}！"]
          and ["dexhand_hi.py", "--seconds", "2"] in HAND["runs"], f"{audio.said} {HAND['runs']}")

    HAND["busy"] = True
    audio.said.clear()
    code, out = run(g1_interact.main, "react", "rps", "--execute")
    check("灵巧手被别的程序占用时：不出拳，并说明原因",
          code == 1 and any("正忙着" in line for line in audio.said), f"{code} {audio.said}")
    HAND["busy"] = False

    code, out = run(g1_interact.main, "show")
    check("show 不加 --execute：列出五套互动的计划",
          code == 0 and all(g1_interact.ROUTINES[name]["zh"] + "”要做的事" in out for name in g1_interact.SHOW)
          and "送你一颗心" in out and "再见，下次见" in out, out)

    code, out = run(g1_interact.main, "react", "dance")
    check("react dance：不认识的互动被拒绝", code == 2 and "不认识" in out, out)

    g1 = make_g1(fsm=3)                       # 坐下状态
    arm, audio = g1.arm, g1.audio
    code, out = run(g1_interact.main, "react", "hello", "--execute")
    check("机器人坐着：拒绝动手臂的互动", code == 3 and arm.calls == [] and audio.said == [], f"{code} {out}")
    code, out = run(g1_interact.main, "react", "rps", "--execute", "--no-hand")
    check("机器人坐着：只说话的互动仍然可以进行",
          code == 0 and audio.said == ["我们来玩石头剪刀布！"], f"{code} {audio.said}")

    # 关键词匹配
    cases = {"你好呀": "hello", "我们玩石头剪刀布吧": "rps", "来比个心": "love", "这个可不行": "no",
             "给我来个飞吻": "kiss", "谢谢你": "thanks", "今天天气不错": None, "hello G1": "hello",
             "this is a test": None}
    for text, expected in cases.items():
        check(f"关键词：“{text}” → {expected}", g1_interact.match_routine(text) == expected,
              f"得到 {g1_interact.match_routine(text)}")
    check("每套带关键词的互动都能被自己的关键词找到",
          all(g1_interact.match_routine(word) == name for name, item in g1_interact.ROUTINES.items()
              for word in item["keywords"]))

    # listen 模式
    g1 = make_g1()
    arm, audio = g1.arm, g1.audio
    real_stdin = sys.stdin
    try:
        sys.stdin = io.StringIO("你好呀\n今天天气不错\n我们玩石头剪刀布吧\n")
        code, out = run(g1_interact.main, "listen")
        check("listen 不加 --execute：只报告每句话会触发哪套互动",
              code == 0 and arm.calls == [] and audio.said == []
              and "→ hello" in out and "没有匹配的互动：今天天气不错" in out and "→ rps" in out, out)

        g1 = make_g1(fsm=1)                   # 阻尼状态：动手臂的互动不做，说话的互动照做
        arm, audio = g1.arm, g1.audio
        sys.stdin = io.StringIO("你好\n我们玩石头剪刀布吧\n")
        HAND["runs"].clear()
        code, out = run(g1_interact.main, "listen", "--execute", "--no-hand")
        check("listen --execute：阻尼状态下跳过动手臂的互动，只说话的互动照做",
              code == 0 and arm.calls == [] and audio.said == ["我们来玩石头剪刀布！"] and "没有执行" in out,
              f"{arm.calls} {audio.said}")
    finally:
        sys.stdin = real_stdin

    failed = RESULTS.count(False)
    print(f"\n{len(RESULTS) - failed} 项通过，{failed} 项失败。")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
