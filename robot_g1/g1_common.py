#!/usr/bin/env python3
"""宇树 G1 的公共部分：连接、手臂动作表、语音、和灵巧手的配合。

g1_actions.py（单个动作和语音）和 g1_interact.py（成套的互动）都用这个文件。
在 S100 上运行，和 g1_walk.py 放在同一个目录（默认 /opt/swarmx/g1-sdk）；
连接、DDS 绑定和安全检查直接复用 g1_walk.py。

手臂动作的编号来自 SDK 的 unitree_sdk2py/g1/arm/g1_arm_action_client.py。
"""
import importlib
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

HERE = str(Path(__file__).resolve().parent)
DEFAULT_INTERFACE = "eth1"    # 本机 G1 的网线接在 S100 的 eth1 上
DEFAULT_DOMAIN = 0

ARM_TIMEOUT_S = 20.0       # ExecuteAction 会阻塞到动作结束：挥手约 7 秒，其余动作没有测过
HOLD_S = 2.0               # 需要放开手臂的动作，做完后保持多久再放开（官方示例用 2 秒）
SETTLE_S = 1.0             # 动作结束后等多久再检查关节位置
BETWEEN_S = 1.0            # 连续做两个动作之间隔多久
COUNTDOWN_S = 3            # --execute 之后、动作开始之前留出的取消时间
SPEECH_S_PER_CHAR = 0.3    # 估计说一句话要多久：每个字按 0.3 秒算（没有实测）
MOVED_RAD = 0.10           # 关节位置相对动作前偏移超过这个值（弧度），才算动过
BACK_RAD = 0.20            # 动作结束后偏移小于这个值（弧度），才算回到原位

HAND_DIR = os.environ.get("DEXHAND_DIR", "/opt/dexrobot/pyzlg_dexhand-0.1.3")  # 灵巧手程序所在的目录
HAND_TIMEOUT_S = 60
HAND_PROGRAMS = ("dexhand_gesture.py", "dexhand_hi.py", "dexhand_grasp.py")

sleep = time.sleep        # 测试时可以换成不等待的版本


# ---- 手臂动作表 ---------------------------------------------------------------------
# needs_release：按 SDK 自带的官方示例（example/g1/high_level/g1_arm_action_example.py），
# 这些动作做完后手臂会停在结束时的姿势，要再执行一次 release（放开手臂）才回到默认姿势。
# verified：已经在这台机器人上实际运行过。
ACTIONS = {}


def _add(name, action_id, sdk_name, zh, needs_release, verified=False):
    ACTIONS[name] = {"name": name, "id": action_id, "sdk": sdk_name, "zh": zh,
                     "needs_release": needs_release, "verified": verified}


_add("release", 99, "release arm", "放开手臂，回到默认姿势", False)
_add("two_hand_kiss", 11, "two-hand kiss", "双手飞吻", False)
_add("left_kiss", 12, "left kiss", "左手飞吻", False)
_add("right_kiss", 13, "right kiss", "右手飞吻", False)
_add("hands_up", 15, "hands up", "举起双手", True)
_add("clap", 17, "clap", "鼓掌", False)
_add("high_five", 18, "high five", "击掌", True)
_add("hug", 19, "hug", "拥抱", True)
_add("heart", 20, "heart", "双手比心", True)
_add("right_heart", 21, "right heart", "右手比心", True)
_add("reject", 22, "reject", "拒绝", True)
_add("right_hand_up", 23, "right hand up", "举起右手", True)
_add("x_ray", 24, "x-ray", "奥特曼光线", True)
_add("face_wave", 25, "face wave", "低位挥手", False)
_add("high_wave", 26, "high wave", "高位挥手", False, verified=True)
_add("shake_hand", 27, "shake hand", "握手", True)


def find_action(text):
    """按名称、编号或 SDK 里的英文名找动作（不区分大小写，空格和下划线等同）。找不到返回 None。"""
    key = text.strip().lower().replace(" ", "_")
    if key in ACTIONS:
        return ACTIONS[key]
    if key.isdigit():
        for action in ACTIONS.values():
            if action["id"] == int(key):
                return action
    return None


def print_action_table():
    print(f"{'名称':16s} {'编号':>4s} {'之后放开手臂':>12s} {'真机试过':>8s}  中文")
    for action in ACTIONS.values():
        later = "是" if action["needs_release"] else "否"
        tried = "是" if action["verified"] else "否"
        print(f"{action['name']:16s} {action['id']:4d} {later:>12s} {tried:>8s}  {action['zh']}")
    print("也可以用 SDK 里的英文名，例如 “high wave”。")


def describe_action_list(data):
    """把 GetActionList 的返回整理成 [(编号或 None, 名称)]。

    SDK 没有说明这个返回的格式，这里尽量兼容几种可能：名称列表（编号按位置推算）、
    “名称到编号”的字典、带 id 和 name 的对象列表。
    """
    if isinstance(data, dict):
        data = data.get("data", data)
    rows = []
    if isinstance(data, dict):
        for key, value in data.items():
            if isinstance(value, int):
                rows.append((value, str(key)))
            elif isinstance(value, str) and str(key).isdigit():
                rows.append((int(key), value))
            else:
                rows.append((None, f"{key}: {value}"))
    elif isinstance(data, list):
        for index, item in enumerate(data):
            if isinstance(item, str):
                rows.append((index, item))
            elif isinstance(item, dict):
                rows.append((item.get("id", item.get("index")), str(item.get("name", item))))
            else:
                rows.append((None, str(item)))
    else:
        rows.append((None, str(data)))
    return rows


# ---- 连接 ---------------------------------------------------------------------------
def load_g1_walk():
    """导入 g1_walk.py：连接和安全检查的代码都在那个文件里。"""
    for folder in (os.environ.get("G1_WALK_DIR"), HERE, "/opt/swarmx/g1-sdk"):
        if folder and os.path.isfile(os.path.join(folder, "g1_walk.py")):
            if folder not in sys.path:
                sys.path.insert(0, folder)
            import g1_walk
            return g1_walk
    raise RuntimeError(
        "找不到 g1_walk.py。把它和本脚本放在同一个目录，"
        "或者用环境变量 G1_WALK_DIR 指定它所在的目录"
    )


def countdown(seconds=COUNTDOWN_S):
    load_g1_walk().countdown(seconds)


class NotReady(RuntimeError):
    """机器人现在不能做手臂动作：没有连上，或者处于零力矩、阻尼、坐下的状态。"""


class MotionMonitor:
    """动作期间记录每个电机的位置相对动作前偏移了多少。"""

    def __init__(self, g1, interval=0.05):
        self.g1 = g1
        self.interval = interval
        self.baseline = g1.positions()
        self.peak = {}                 # 电机序号 -> 相对动作前位置的最大偏移（弧度）
        self._stop = threading.Event()
        self._thread = None

    def start(self):
        if self.baseline is not None:
            self._thread = threading.Thread(target=self._run, daemon=True)
            self._thread.start()

    def _run(self):
        while not self._stop.wait(self.interval):
            self.sample()

    def sample(self):
        current = self.g1.positions()
        if current is None:
            return
        for index, (now, before) in enumerate(zip(current, self.baseline)):
            if now is None or before is None:
                continue
            delta = abs(now - before)
            if delta > self.peak.get(index, 0.0):
                self.peak[index] = delta

    def stop(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2)
        self.sample()

    def summary(self):
        """返回 (是否动过, 偏移最大的几个电机 [(序号, 偏移)], 当前最大偏移)；没有低层状态时返回 None。"""
        if self.baseline is None:
            return None
        top = sorted(self.peak.items(), key=lambda item: -item[1])[:4]
        current = self.g1.positions()
        now = 0.0
        if current is not None:
            now = max((abs(a - b) for a, b in zip(current, self.baseline)
                       if a is not None and b is not None), default=0.0)
        moved = bool(top) and top[0][1] >= MOVED_RAD
        return moved, top, now


class G1:
    """连上的一台 G1。loco、arm、low、audio 在测试里可以换成假的对象。"""

    def __init__(self, walk, loco, arm, low, audio=None):
        self.walk = walk      # g1_walk 模块
        self.loco = loco      # 运动（sport）服务
        self.arm = arm        # 手臂动作（arm）服务
        self.low = low        # rt/lowstate 的订阅，用来读关节位置
        self.audio = audio    # 语音（voice）服务，用到时才创建

    @classmethod
    def connect(cls, interface, domain=DEFAULT_DOMAIN, peer=None, address=None):
        walk = load_g1_walk()
        walk.ensure_sdk_path()
        walk.preflight(interface)
        dds_address = address or walk.pick_g1_address(interface)
        channel = walk.init_channel(interface, domain, peer, dds_address)
        from unitree_sdk2py.idl.unitree_hg.msg.dds_ import LowState_
        low = walk.TopicWatcher(channel, "rt/lowstate", LowState_)
        loco = walk.make_client()
        module = importlib.import_module("unitree_sdk2py.g1.arm.g1_arm_action_client")
        arm = module.G1ArmActionClient()
        arm.SetTimeout(ARM_TIMEOUT_S)
        arm.Init()
        return cls(walk, loco, arm, low)

    def close(self):
        self.low.close()

    # ---- 状态 ----
    def fsm(self):
        code, fsm = self.walk.get_fsm(self.loco)
        return code, fsm

    def check(self):
        """只读：打印 FSM 和姿态。连不上时返回 False。"""
        code, fsm = self.fsm()
        print(f"GetFsmId: code={self.walk.rpc_error_text(code)}, FSM={self.walk.fsm_text(fsm)}")
        if code != 0:
            print("读不到 G1 的运动服务。检查网线是否接在 G1 的开发者网口和 S100 的网卡上，"
                  "以及网卡上是否有 192.168.123.x 的地址。")
            return False
        self.low.wait(self.walk.STATE_WAIT_S)
        low = self.low.latest()
        if low is None:
            print("没有收到 rt/lowstate，读不到关节位置。")
        else:
            rpy = [float(v) for v in low.imu_state.rpy]
            print(f"姿态（横滚、俯仰、偏航，弧度）：({rpy[0]:+.3f}, {rpy[1]:+.3f}, {rpy[2]:+.3f})，"
                  f"电机槽位 {len(low.motor_state)} 个")
        return True

    def require_ready(self, what="手臂动作"):
        """确认能做动作，否则抛出 NotReady。"""
        code, fsm = self.fsm()
        print(f"GetFsmId: code={self.walk.rpc_error_text(code)}, FSM={self.walk.fsm_text(fsm)}")
        if code != 0:
            raise NotReady("读不到 G1 的运动服务，见 `g1_walk.py check` 的排查提示。")
        blocked = self.walk.FSM_NOT_MOVABLE
        if fsm in blocked:
            raise NotReady(f"机器人当前处于{blocked[fsm]}状态（FSM {fsm}），不能做{what}。"
                           "先让机器人站起来。")
        return fsm

    def positions(self):
        """最近一帧里每个电机的位置（弧度）的列表；还没有数据时返回 None。"""
        low = self.low.latest()
        if low is None:
            return None
        values = []
        for motor in low.motor_state:
            q = getattr(motor, "q", None)
            values.append(float(q) if q is not None else None)
        return values

    # ---- 手臂动作 ----
    def release(self):
        """放开手臂，回到默认姿势。"""
        started = time.monotonic()
        code = self.arm.ExecuteAction(ACTIONS["release"]["id"])
        print(f"放开手臂（ExecuteAction 99）返回 {self.walk.rpc_error_text(code)}，"
              f"用时 {time.monotonic() - started:.1f} 秒", flush=True)
        return code

    def run_action(self, action, hold=HOLD_S):
        """做一个手臂动作。需要放开手臂的动作会自动放开。返回 (错误码, 用时秒)。"""
        monitor = MotionMonitor(self)
        monitor.start()
        print(f"执行 {action['name']}（ExecuteAction {action['id']}）…", flush=True)
        started = time.monotonic()
        try:
            code = self.arm.ExecuteAction(action["id"])
        except KeyboardInterrupt:
            # 动作可能还在进行。放开手臂，让它回到默认姿势。
            print("\n动作被中断，发送放开手臂…", flush=True)
            try:
                self.release()
            except KeyboardInterrupt:
                pass
            raise
        elapsed = time.monotonic() - started
        print(f"ExecuteAction({action['id']}) 返回 {self.walk.rpc_error_text(code)}，用时 {elapsed:.1f} 秒")
        if code == 3104:
            print("  3104 是等待应答超时：动作可能还在执行，先等它做完。")
        if code == 0 and action["needs_release"]:
            sleep(hold)
            self.release()
        monitor.stop()
        sleep(SETTLE_S)
        monitor.sample()
        self._report_motion(monitor, action)
        return code, elapsed

    def _report_motion(self, monitor, action):
        result = monitor.summary()
        if result is None:
            print("  没有收到 rt/lowstate，无法确认关节是否动了。")
            return
        moved, top, now = result
        if not moved:
            print("  警告：动作期间没有检测到关节运动，动作可能没有执行。")
            return
        detail = "，".join(f"{index} 号偏移 {delta:.2f}" for index, delta in top)
        print(f"  动作期间变化最大的电机：{detail}（弧度）")
        if now < BACK_RAD:
            print("  关节已经回到动作前的位置。")
        else:
            print(f"  注意：现在仍有关节偏离动作前的位置（最大 {now:.2f} 弧度）。"
                  "如果是需要放开手臂的动作，运行 `g1_actions.py do release --execute`。")

    # ---- 语音和灯 ----
    def speaker(self):
        if self.audio is None:
            module = importlib.import_module("unitree_sdk2py.g1.audio.g1_audio_client")
            cls = getattr(module, "AudioClient", None) or getattr(module, "G1AudioClient")
            self.audio = cls()
            self.audio.SetTimeout(10.0)
            self.audio.Init()
        return self.audio

    def say(self, text, wait=True):
        """让 G1 说一句话。wait 为真时，按字数估计说话时间并等它说完。返回错误码。"""
        code = self.speaker().TtsMaker(text, 0)
        print(f"说：“{text}”（TTS 返回 {self.walk.rpc_error_text(code)}）", flush=True)
        if wait and code == 0:
            sleep(max(1.0, len(text) * SPEECH_S_PER_CHAR))
        return code

    def get_volume(self):
        return self.speaker().GetVolume()

    def set_volume(self, volume):
        return self.speaker().SetVolume(volume)

    def light(self, red, green, blue):
        return self.speaker().LedControl(red, green, blue)


# ---- 灵巧手配合 ---------------------------------------------------------------------
def hand_is_busy():
    """S100 上是否有程序正在使用灵巧手。灵巧手的 CAN 适配器同一时刻只能被一个程序占用。"""
    try:
        result = subprocess.run(["pgrep", "-f", r"dexhand_(gesture|hi|grasp)\.py"],
                                capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


def hand_command(*args):
    return [sys.executable, *args]


def run_hand(args, timeout=HAND_TIMEOUT_S):
    """运行一个灵巧手程序并等它结束。返回 (退出码, 标准输出)。"""
    directory = HAND_DIR
    if not os.path.isfile(os.path.join(directory, args[0])):
        print(f"找不到灵巧手程序 {os.path.join(directory, args[0])}，跳过这一步。")
        return 1, ""
    try:
        result = subprocess.run(hand_command(*args), cwd=directory, capture_output=True,
                                text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        print(f"灵巧手程序 {args[0]} 超过 {timeout:.0f} 秒没有结束。")
        return 124, ""
    if result.returncode != 0:
        reason = result.stderr.strip().splitlines()[-1] if result.stderr.strip() else "没有说明"
        print(f"灵巧手程序 {args[0]} 没有成功：{reason}")
    return result.returncode, result.stdout


def start_hand(args):
    """在后台启动一个灵巧手程序，不和 G1 的动作互相等待。返回进程对象。"""
    directory = HAND_DIR
    if not os.path.isfile(os.path.join(directory, args[0])):
        print(f"找不到灵巧手程序 {os.path.join(directory, args[0])}，跳过这一步。")
        return None
    return subprocess.Popen(hand_command(*args), cwd=directory,
                            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)


def wait_hand(process):
    """等后台的灵巧手程序结束。成功返回 0。"""
    if process is None:
        return 1
    try:
        _, stderr = process.communicate(timeout=HAND_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        process.kill()
        print(f"后台的灵巧手程序超过 {HAND_TIMEOUT_S:.0f} 秒没有结束。")
        return 124
    if process.returncode != 0:
        reason = stderr.strip().splitlines()[-1] if stderr.strip() else "没有说明"
        print(f"后台的灵巧手程序没有成功：{reason}")
    return process.returncode
