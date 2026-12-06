#!/usr/bin/env python3
"""宇树 G1 人形机器人：通过官方 SDK2（CycloneDDS）向前走两步。

默认只读取状态并打印将要发送的指令，不动机器人。加 --execute 才会真正让 G1 动。

在 S100 上运行。先把 G1 背部的开发者网口（LAN 口）用网线接到 S100 的 eth0 或 eth1，
再给该网卡配一个 192.168.123.0/24 的地址（G1 的地址是 192.168.123.161）。
本机当前接在 eth1（这个口同时还有狗的 192.168.127.10）：

    sudo ip addr replace 192.168.123.100/24 dev eth1
    ping -c 3 192.168.123.161

    python3 g1_walk.py check --interface eth1                 # 只读：FSM、姿态
    python3 g1_walk.py walk --interface eth1                 # 只打印计划，不发送
    python3 g1_walk.py walk --interface eth1 --execute       # 真正向前走两步
    python3 g1_walk.py greet --interface eth1 --execute      # 站立挥手打招呼
    python3 g1_walk.py stop --interface eth1 --execute       # 只发 StopMove

一块网卡有多个 IP 时（eth1 同时有 192.168.127.10 和 192.168.123.100），CycloneDDS
默认选第一个，包发不到 G1。脚本会自动找网卡上 192.168.123.x 的地址并绑定它；
也可以用 --address 192.168.123.100 手动指定。

SDK 默认从 /opt/swarmx/g1-sdk/python 加载，可用环境变量 G1_SDK 覆盖。

重要：
  * G1 的 DDS 服务绑定在内部开发者网口上。局域网地址（10.20.40.100）能 ping 通，
    但 DDS 收不到任何包，GetFsmId 会返回 3102（客户端发送失败）。必须用网线。
  * 运行前让机器人站稳、周围至少留出 1 米空间，并把遥控器/App 的急停放在手边。
  * Ctrl+C 会发送 StopMove()；需要立即停下时用机器人本身的急停。
"""

import argparse
import ipaddress
import os
import signal
import subprocess
import sys
import threading
import time

SDK_PATH = os.environ.get("G1_SDK", "/opt/swarmx/g1-sdk/python")

DEFAULT_INTERFACE = "eth0"
DEFAULT_DOMAIN = 0
DEFAULT_STEPS = 2
# G1 没有"步数"接口，运动接口只按米和速度计。一步按 0.3 米估算，两步约 0.6 米。
DEFAULT_STEP_M = 0.3
DEFAULT_SPEED = 0.3          # 米/秒。官方示例用的是 0.3
MAX_DURATION_S = 10.0        # 单次速度指令的时长上限，超过就拒绝，避免算错距离走太远
RPC_TIMEOUT_S = 10.0
COUNTDOWN_S = 3              # --execute 前留给 Ctrl+C 的时间
STATE_WAIT_S = 2.0           # 等一条 rt/lowstate 的时间

# unitree_sdk2py 的 RPC 错误码（rpc/internal.py）
RPC_ERRORS = {
    3001: "未知错误",
    3102: "客户端发送失败：DDS 没有连上目标服务（服务名不在线 / 网卡或网络不对）",
    3103: "本机没有注册这个 API",
    3104: "等待服务应答超时",
    3105: "应答的 api_id 不匹配",
    3106: "API 数据错误",
    3107: "租约无效",
    3201: "服务端发送失败",
    3202: "服务端内部错误",
    3203: "服务端没有实现这个 API",
    3204: "服务端参数错误",
    3205: "服务端拒绝租约",
    3206: "服务端租约不存在",
    3207: "服务端租约已存在",
}

# G1 sport 服务的 FSM（来自官方 LocoClient 的封装）
FSM_NAMES = {
    0: "zero torque（零力矩）",
    1: "damp（阻尼）",
    2: "squat（下蹲）",
    3: "sit（坐下）",
    4: "stand（站立）",
    500: "start（行走/运动模式）",
    702: "lie2standup（从躺到站）",
    706: "squat2standup（从蹲到站）",
}
FSM_NOT_MOVABLE = {0: "零力矩", 1: "阻尼", 3: "坐下"}


def ensure_sdk_path():
    if os.path.isdir(SDK_PATH) and SDK_PATH not in sys.path:
        sys.path.insert(0, SDK_PATH)


def init_channel(interface, domain, peer=None, address=None):
    """初始化进程级 DDS。返回 unitree_sdk2py.core.channel 模块。

    address 用来指定 CycloneDDS 绑定的本机 IP。一块网卡上有多个 IP 时（例如 eth1
    同时有 192.168.127.10 和 192.168.123.100），CycloneDDS 默认选第一个，包就发不到
    G1 的 192.168.123.161 上；这时必须用 address 指定 192.168.123.x。
    """
    ensure_sdk_path()
    try:
        from unitree_sdk2py.core import channel
    except ImportError as exc:
        raise RuntimeError(
            f"找不到 unitree_sdk2py（{SDK_PATH}）。用环境变量 G1_SDK 指向 SDK 的 python 目录"
        ) from exc

    if address:
        # 只写 address、不写 name：CycloneDDS 按地址选网卡（name+address 必须匹配同一块
        # 网卡，而 secondary IP 配 name 会报 "do not match the same interface"）。
        address = str(ipaddress.IPv4Address(address))
        channel.ChannelConfigHasInterface = channel.ChannelConfigHasInterface.replace(
            '<NetworkInterface name="$__IF_NAME__$" priority="default" multicast="default"/>',
            f'<NetworkInterface address="{address}" priority="default" multicast="default"/>',
        )

    if peer:
        # 组播被挡住时用单播发现：指定对端地址，关掉组播
        peer_address = str(ipaddress.IPv4Address(peer))
        channel.ChannelConfigHasInterface = channel.ChannelConfigHasInterface.replace(
            "</General>",
            "<AllowMulticast>false</AllowMulticast></General>"
            f'<Discovery><Peers><Peer Address="{peer_address}"/></Peers></Discovery>',
        )

    channel.ChannelFactoryInitialize(domain, interface)
    return channel


def pick_g1_address(interface):
    """从网卡的 IPv4 地址里找 192.168.123.0/24 的那个，返回不带掩码的地址。"""
    network = ipaddress.IPv4Network("192.168.123.0/24")
    for cidr in interface_ipv4(interface):
        ip = ipaddress.IPv4Interface(cidr).ip
        if ip in network:
            return str(ip)
    return None


def rpc_error_text(code):
    name = RPC_ERRORS.get(code)
    return f"{code}（{name}）" if name else str(code)


def fsm_text(fsm):
    if fsm is None:
        return "未知"
    name = FSM_NAMES.get(fsm)
    return f"{fsm}（{name}）" if name else str(fsm)


def interface_ipv4(interface):
    """读网卡的 IPv4 地址；读不到返回空列表。"""
    try:
        out = subprocess.run(
            ["ip", "-4", "-o", "addr", "show", "dev", interface],
            capture_output=True, text=True, timeout=3,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    addrs = []
    for line in out.stdout.splitlines():
        parts = line.split()
        if "inet" in parts:
            addrs.append(parts[parts.index("inet") + 1])
    return addrs


def interface_is_up(interface):
    try:
        with open(f"/sys/class/net/{interface}/operstate", "r", encoding="ascii") as fh:
            return fh.read().strip() in ("up", "unknown")
    except OSError:
        return False


def preflight(interface):
    """连接前提醒：接口存在、已插网线、地址在 192.168.123.0/24。"""
    ok = True
    if not os.path.isdir(f"/sys/class/net/{interface}"):
        print(f"错误：S100 上没有网卡 {interface}")
        return False
    if not interface_is_up(interface):
        print(f"错误：{interface} 没有链路（没插网线或对端没上电）")
        ok = False
    addrs = interface_ipv4(interface)
    in_subnet = any(
        ipaddress.IPv4Interface(a).ip in ipaddress.IPv4Network("192.168.123.0/24")
        for a in addrs
    )
    if not in_subnet:
        print(
            f"提醒：{interface} 的地址是 {addrs or '（无）'}，不在 192.168.123.0/24。"
            f"先执行：sudo ip addr add 192.168.123.100/24 dev {interface}"
        )
        ok = False
    return ok


class TopicWatcher:
    """订阅一个 DDS 话题，保存最近一条消息。"""

    def __init__(self, channel_module, topic, msg_type):
        self._event = threading.Event()
        self._lock = threading.Lock()
        self._latest = None
        self._sub = channel_module.ChannelSubscriber(topic, msg_type)
        self._sub.Init(self._on_message, 10)
        self.topic = topic

    def _on_message(self, message):
        with self._lock:
            self._latest = message
        self._event.set()

    def wait(self, timeout):
        return self._event.wait(timeout)

    def latest(self):
        with self._lock:
            return self._latest

    def close(self):
        try:
            self._sub.Close()
        except Exception:
            pass


def make_client(timeout=RPC_TIMEOUT_S):
    ensure_sdk_path()
    from unitree_sdk2py.g1.loco.g1_loco_client import LocoClient

    client = LocoClient()
    client.SetTimeout(timeout)
    client.Init()
    return client


def get_fsm(client):
    code, fsm = client.GetFsmId()
    return code, fsm


def print_state(low, pressure):
    if low is not None:
        imu = low.imu_state
        rpy = [float(v) for v in imu.rpy]
        print(
            f"rt/lowstate: mode_machine={low.mode_machine} mode_pr={low.mode_pr} "
            f"rpy=({rpy[0]:+.3f}, {rpy[1]:+.3f}, {rpy[2]:+.3f}) "
            f"电机数={len(low.motor_state)}"
        )
    else:
        print(f"rt/lowstate: {STATE_WAIT_S:.0f} 秒内没有收到数据")

    if pressure is not None:
        values = [float(v) for v in pressure.pressure]
        nonzero = sum(1 for v in values if abs(v) > 1e-6)
        print(f"rt/pressuresensorstate: 12 路中 {nonzero} 路有读数，合计 {sum(values):.1f}")
    else:
        print(f"rt/pressuresensorstate: {STATE_WAIT_S:.0f} 秒内没有收到数据")


def countdown(seconds):
    for remaining in range(seconds, 0, -1):
        print(f"  {remaining} 秒后发送，Ctrl+C 取消…", flush=True)
        time.sleep(1)


def stop_move(client):
    # 官方 StopMove() 内部就是 SetVelocity(0, 0, 0)，但它不返回错误码；
    # 这里直接调 SetVelocity 以便打印服务端的返回。
    code = client.SetVelocity(0.0, 0.0, 0.0, 1.0)
    print(f"StopMove（SetVelocity 0,0,0）返回 {rpc_error_text(code)}")
    return code


def do_walk(client, steps, step_m, speed, distance=None):
    if distance is None:
        distance = steps * step_m
    duration = distance / speed
    if distance == steps * step_m:
        plan = f"{steps} 步 × {step_m:.2f} 米"
    else:
        plan = f"指定距离"
    print(
        f"计划：{plan} = {distance:.2f} 米，"
        f"速度 {speed:.2f} 米/秒，时长 {duration:.2f} 秒"
    )
    if duration > MAX_DURATION_S:
        raise RuntimeError(
            f"算出来要 {duration:.1f} 秒，超过上限 {MAX_DURATION_S:.0f} 秒。检查步长/速度参数"
        )

    countdown(COUNTDOWN_S)
    try:
        code = client.SetVelocity(speed, 0.0, 0.0, duration)
        print(f"SetVelocity 返回 {rpc_error_text(code)}")
        if code != 0:
            return code
        # 指令带时长，机器人到时会自己停；这里多等一点再补一条 StopMove
        time.sleep(duration + 0.3)
    finally:
        stop_move(client)
    return 0


def do_greet(action_id):
    # 实测：在 FSM 802（站立/正常模式）下，LocoClient.SetTaskId(0)（WaveHand）虽然返回 0，
    # 但手臂完全不动。真正有效的是手臂动作服务 arm 的 ExecuteAction：
    #   25 = wave_under_head，26 = wave_above_head，27 = shake_hand
    # ExecuteAction 会阻塞到动作结束（约 7 秒），所以 timeout 要给够。
    ensure_sdk_path()
    from unitree_sdk2py.g1.arm.g1_arm_action_client import G1ArmActionClient

    arm = G1ArmActionClient()
    arm.SetTimeout(15.0)
    arm.Init()
    print(f"计划：G1ArmActionClient.ExecuteAction({action_id}) 挥手")
    countdown(COUNTDOWN_S)
    code = arm.ExecuteAction(action_id)
    print(f"ExecuteAction({action_id}) 返回 {rpc_error_text(code)}")
    if code == 3104:
        print("  3104 是客户端等待应答超时；动作可能仍在执行，等几秒看手臂。")
    return code


def do_stand(client):
    # 官方 Damp()/Squat2StandUp() 只是 SetFsmId(1)/SetFsmId(706) 的封装，不返回错误码；
    # 这里直接调 SetFsmId 以便打印服务端的返回。
    print("计划：SetFsmId(1)（阻尼）→ 0.5 秒 → SetFsmId(706)（从蹲姿站起）")
    countdown(COUNTDOWN_S)
    code = client.SetFsmId(1)
    print(f"SetFsmId(1) 返回 {rpc_error_text(code)}")
    if code != 0:
        return code
    time.sleep(0.5)
    code = client.SetFsmId(706)
    print(f"SetFsmId(706) 返回 {rpc_error_text(code)}")
    time.sleep(2.0)
    return code


def main():
    parser = argparse.ArgumentParser(
        description="宇树 G1：通过 SDK2 DDS 向前走 N 步（默认只检查，不动机器人）",
    )
    parser.add_argument(
        "action", nargs="?", default="check",
        choices=["check", "walk", "greet", "stop", "stand"],
        help="check=只读状态；walk=走 N 步；greet=挥手打招呼；stop=只发 StopMove；stand=阻尼后站起",
    )
    parser.add_argument("--interface", default=DEFAULT_INTERFACE,
                        help=f"接 G1 的网卡名（默认 {DEFAULT_INTERFACE}）")
    parser.add_argument("--domain", type=int, default=DEFAULT_DOMAIN,
                        help=f"DDS 域（默认 {DEFAULT_DOMAIN}）")
    parser.add_argument("--peer", default=None,
                        help="组播不通时指定单播发现的对端 IP（例如 192.168.123.161）")
    parser.add_argument("--address", default=None,
                        help="指定 CycloneDDS 绑定的本机 IP；默认自动选网卡上 192.168.123.x 的地址")
    parser.add_argument("--steps", type=int, default=DEFAULT_STEPS,
                        help=f"走几步（默认 {DEFAULT_STEPS}）")
    parser.add_argument("--step-length", type=float, default=DEFAULT_STEP_M,
                        help=f"一步按多少米估算（默认 {DEFAULT_STEP_M}）")
    parser.add_argument("--distance", type=float, default=None,
                        help="直接指定前进距离（米），优先于 --steps × --step-length")
    parser.add_argument("--action-id", type=int, default=26,
                        help="打招呼的手臂动作 ID：25=wave_under_head，26=wave_above_head（默认），27=shake_hand")
    parser.add_argument("--speed", type=float, default=DEFAULT_SPEED,
                        help=f"前进速度，米/秒（默认 {DEFAULT_SPEED}）")
    parser.add_argument("--execute", action="store_true",
                        help="真正发送会让机器人动起来的指令")
    args = parser.parse_args()

    if args.steps <= 0 or args.step_length <= 0 or args.speed <= 0:
        parser.error("--steps / --step-length / --speed 必须是正数")
    if args.distance is not None and args.distance <= 0:
        parser.error("--distance 必须是正数")

    print("==== 宇树 G1 行走 ====")
    print(f"网卡 {args.interface}，DDS 域 {args.domain}，"
          f"动作 {args.action}，{'执行' if args.execute else '只检查'}")

    preflight(args.interface)
    dds_address = args.address or pick_g1_address(args.interface)
    if dds_address:
        print(f"CycloneDDS 绑定本机地址 {dds_address}")
    try:
        channel_module = init_channel(args.interface, args.domain, args.peer, dds_address)
    except Exception as exc:
        print(f"错误：DDS 初始化失败：{exc}")
        return 2

    ensure_sdk_path()
    from unitree_sdk2py.idl.unitree_hg.msg.dds_ import LowState_, PressSensorState_

    low_watcher = TopicWatcher(channel_module, "rt/lowstate", LowState_)
    pressure_watcher = TopicWatcher(channel_module, "rt/pressuresensorstate", PressSensorState_)
    client = make_client()

    try:
        code, fsm = get_fsm(client)
        print(f"GetFsmId: code={rpc_error_text(code)}, FSM={fsm_text(fsm)}")
        if code != 0:
            print("错误：读不到 G1 的 sport 服务。检查网线、eth0 地址和 DDS 域。")
            if code == 3102:
                print(
                    "  3102 表示请求没有发出去：DDS 找不到 sport 服务。\n"
                    "  G1 的 DDS 只在内部开发者网口上。先确认网线接在 S100 的"
                    " eth0/eth1，并给该网卡配 192.168.123.100/24。\n"
                    "  如果网卡上还有别的 IP（例如 eth1 的 192.168.127.10），"
                    "用 --address 192.168.123.100 指定 DDS 绑定的本机地址。"
                )
            return 2

        low_watcher.wait(STATE_WAIT_S)
        pressure_watcher.wait(STATE_WAIT_S)
        print_state(low_watcher.latest(), pressure_watcher.latest())

        if args.action == "check":
            print("只检查，不发送任何运动指令。")
            return 0

        if not args.execute:
            if args.action == "walk":
                distance = args.distance if args.distance is not None else args.steps * args.step_length
                print(
                    f"将发送：SetVelocity({args.speed}, 0, 0, "
                    f"{distance / args.speed:.2f})，然后 StopMove。加 --execute 才真正执行。"
                )
            elif args.action == "greet":
                print(f"将发送：G1ArmActionClient.ExecuteAction({args.action_id})（挥手）。"
                      "加 --execute 才真正执行。")
            elif args.action == "stop":
                print("将发送：StopMove。加 --execute 才真正执行。")
            elif args.action == "stand":
                print("将发送：Damp → Squat2StandUp。加 --execute 才真正执行。")
            return 0

        fsm_value = fsm
        if args.action in ("walk", "greet") and fsm_value in FSM_NOT_MOVABLE:
            print(
                f"拒绝执行：机器人当前是 {FSM_NOT_MOVABLE[fsm_value]}（FSM {fsm_value}）。\n"
                "  先让机器人站稳：在 App / 遥控器上站起来，或运行 `stand --execute`。"
            )
            return 3
        if args.action == "stand" and fsm_value in (4, 500):
            print(f"当前 FSM 是 {FSM_NAMES.get(fsm_value, fsm_value)}，已经站着，不需要再站起。")
            return 0

        # Ctrl+C / SIGTERM 时尽量补一条 StopMove
        def on_signal(_signum, _frame):
            raise KeyboardInterrupt

        old_int = signal.signal(signal.SIGINT, on_signal)
        old_term = signal.signal(signal.SIGTERM, on_signal)
        try:
            if args.action == "walk":
                return do_walk(client, args.steps, args.step_length, args.speed, args.distance)
            if args.action == "greet":
                return do_greet(args.action_id)
            if args.action == "stop":
                countdown(COUNTDOWN_S)
                return stop_move(client)
            if args.action == "stand":
                return do_stand(client)
        except KeyboardInterrupt:
            print("\n收到中断，发送 StopMove…")
            stop_move(client)
            return 130
        finally:
            signal.signal(signal.SIGINT, old_int)
            signal.signal(signal.SIGTERM, old_term)
    finally:
        low_watcher.close()
        pressure_watcher.close()


if __name__ == "__main__":
    sys.exit(main())
