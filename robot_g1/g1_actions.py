#!/usr/bin/env python3
"""宇树 G1：单个手臂动作、说话、音量和灯带。

默认只打印计划，不让机器人动。加 --execute 才真正做手臂动作。
说话、调音量和开灯不会让机器人动，不需要 --execute。

在 S100 上运行，和 g1_walk.py、g1_common.py 放在同一个目录：
    python3 g1_actions.py list                      # 列出已知的手臂动作（不用连接机器人）
    python3 g1_actions.py list --from-robot         # 另外向机器人查询它支持的动作
    python3 g1_actions.py check                     # 只读：状态和姿态
    python3 g1_actions.py do high_five              # 只打印计划
    python3 g1_actions.py do high_five --execute    # 击掌，2 秒后自动放开手臂
    python3 g1_actions.py do 26 --execute           # 也可以用编号
    python3 g1_actions.py do "high wave" --execute  # 或 SDK 里的英文名
    python3 g1_actions.py do clap --times 3 --execute
    python3 g1_actions.py say 大家好，我是 G1！
    python3 g1_actions.py volume                    # 读取音量
    python3 g1_actions.py volume --set 85           # 设置音量
    python3 g1_actions.py light 0 255 0             # 灯带变绿

注意：
  * 击掌、拥抱、举手等动作会把手臂伸出去。运行前让 G1 周围至少留出 1 米空间，
    并把遥控器或 App 的急停放在手边。
  * 只有“高位挥手”（26）在这台机器人上实际运行过，其余动作还没有在真机上试过。
  * Ctrl+C 不能立刻打断一个正在做的动作；动作做完或超时后，程序会让手臂放开。
    需要立即停下时，用机器人自带的急停。
"""

import argparse
import sys

from g1_common import (ACTIONS, BETWEEN_S, COUNTDOWN_S, DEFAULT_DOMAIN, DEFAULT_INTERFACE,
                       HOLD_S, G1, NotReady, countdown, describe_action_list, find_action,
                       print_action_table, sleep)

MIN_VOLUME, MAX_VOLUME = 0, 100


def cmd_robot_list(g1):
    """向机器人查询它支持的动作，并标出哪些是动作表里已经知道的。"""
    code, data = g1.arm.GetActionList()
    print(f"GetActionList 返回 {g1.walk.rpc_error_text(code)}")
    if code != 0:
        return 1
    known = {action["id"]: action["name"] for action in ACTIONS.values()}
    print("机器人报告的动作：")
    for action_id, name in describe_action_list(data):
        note = f"（动作表里叫 {known[action_id]}）" if action_id in known else ""
        shown = str(action_id) if action_id is not None else "?"
        print(f"  编号 {shown:>4s}  {name}  {note}")
    return 0


def cmd_do(g1, args):
    chosen, unknown = [], []
    for text in args.actions:
        action = find_action(text)
        if action is None:
            unknown.append(text)
        else:
            chosen.append(action)
    if unknown:
        print("不认识的动作：" + "、".join(unknown) + "。运行 `g1_actions.py list` 查看名称和编号。")
        return 2

    queue = chosen * args.times
    print("计划：")
    for index, action in enumerate(queue, start=1):
        later = "，然后放开手臂" if action["needs_release"] else ""
        print(f"  {index}. {action['zh']}（ExecuteAction {action['id']}）{later}")
    if not args.execute:
        print("加 --execute 才真正执行。")
        return 0

    g1.require_ready()
    countdown(COUNTDOWN_S)
    for index, action in enumerate(queue):
        if index:
            sleep(BETWEEN_S)
        code, _ = g1.run_action(action, hold=args.hold)
        if code != 0:
            print("动作没有成功，后面的不再做。")
            return 1
    return 0


def cmd_volume(g1, args):
    if args.set is None:
        code, data = g1.get_volume()
        print(f"GetVolume 返回 {g1.walk.rpc_error_text(code)}，音量 {data}")
        return 0 if code == 0 else 1
    code = g1.set_volume(args.set)
    print(f"SetVolume({args.set}) 返回 {g1.walk.rpc_error_text(code)}")
    return 0 if code == 0 else 1


def cmd_light(g1, args):
    code = g1.light(args.red, args.green, args.blue)
    print(f"LedControl({args.red}, {args.green}, {args.blue}) 返回 {g1.walk.rpc_error_text(code)}")
    return 0 if code == 0 else 1


def build_parser():
    parser = argparse.ArgumentParser(description="宇树 G1：单个手臂动作和语音（默认只打印计划）")
    # 连接选项定义在每个子命令里，所以要写在子命令后面，例如 `do high_wave --interface eth1`
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--interface", default=DEFAULT_INTERFACE,
                        help=f"接 G1 的网卡名（默认 {DEFAULT_INTERFACE}）")
    common.add_argument("--domain", type=int, default=DEFAULT_DOMAIN, help="DDS 域")
    common.add_argument("--peer", default=None, help="组播不通时，指定单播发现的对端 IP")
    common.add_argument("--address", default=None,
                        help="指定 DDS 绑定的本机 IP；默认自动选网卡上 192.168.123.x 的地址")
    sub = parser.add_subparsers(dest="command", required=True)

    listing = sub.add_parser("list", help="列出手臂动作", parents=[common])
    listing.add_argument("--from-robot", action="store_true",
                         help="另外连接机器人，查询它支持的动作")
    sub.add_parser("check", help="只读：打印状态和姿态", parents=[common])

    doing = sub.add_parser("do", help="做一个或几个手臂动作", parents=[common])
    doing.add_argument("actions", nargs="+", help="动作的名称、编号或 SDK 里的英文名")
    doing.add_argument("--times", type=int, default=1, help="每个动作重复几次")
    doing.add_argument("--hold", type=float, default=HOLD_S,
                       help=f"需要放开手臂的动作，做完后保持几秒再放开（默认 {HOLD_S}）")
    doing.add_argument("--execute", action="store_true", help="真正让 G1 动")

    saying = sub.add_parser("say", help="让 G1 说一句话", parents=[common])
    saying.add_argument("text", nargs="+", help="要说的内容")
    saying.add_argument("--no-wait", action="store_true", help="不等它说完就返回")

    volume = sub.add_parser("volume", help="读取或设置音量", parents=[common])
    volume.add_argument("--set", type=int, default=None, metavar="N", help="音量，0–100")

    light = sub.add_parser("light", help="设置灯带颜色", parents=[common])
    for name in ("red", "green", "blue"):
        light.add_argument(name, type=int, help="0–255")
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "do" and args.times < 1:
        parser.error("--times 至少是 1")
    if args.command == "volume" and args.set is not None and not MIN_VOLUME <= args.set <= MAX_VOLUME:
        parser.error(f"音量要在 {MIN_VOLUME}–{MAX_VOLUME} 之间")
    if args.command == "light" and any(not 0 <= v <= 255 for v in (args.red, args.green, args.blue)):
        parser.error("颜色分量要在 0–255 之间")

    if args.command == "list" and not args.from_robot:
        print_action_table()
        return 0

    try:
        g1 = G1.connect(args.interface, args.domain, args.peer, args.address)
    except (RuntimeError, OSError) as error:
        print(f"错误：连接 G1 失败：{error}")
        return 2
    try:
        if args.command == "check":
            return 0 if g1.check() else 2
        if args.command == "list":
            return cmd_robot_list(g1)
        if args.command == "do":
            return cmd_do(g1, args)
        if args.command == "say":
            code = g1.say(" ".join(args.text), wait=not args.no_wait)
            return 0 if code == 0 else 1
        if args.command == "volume":
            return cmd_volume(g1, args)
        return cmd_light(g1, args)
    except NotReady as error:
        print(f"拒绝执行：{error}")
        return 3
    except KeyboardInterrupt:
        print("\n已中断。")
        return 130
    finally:
        g1.close()


if __name__ == "__main__":
    sys.exit(main())
