#!/usr/bin/env python3
"""宇树 G1：成套的互动，把说话、手臂动作和灵巧手配合起来。

默认只打印一套互动要做的事，不让机器人动。加 --execute 才真正执行。

在 S100 上运行，和 g1_walk.py、g1_common.py 放在同一个目录：
    python3 g1_interact.py list                    # 列出所有互动（不用连接机器人）
    python3 g1_interact.py react hello             # 只打印这套互动要做的事
    python3 g1_interact.py react hello --execute   # 说“大家好”并挥手，灵巧手同时打招呼
    python3 g1_interact.py react love --execute    # 双手比心
    python3 g1_interact.py react rps --execute     # G1 主持，灵巧手出一次拳
    python3 g1_interact.py show --execute          # 依次表演：打招呼、介绍伙伴、比心、鼓掌、再见
    python3 g1_interact.py listen --execute        # 逐行读入句子，按关键词做对应的互动
    ... | python3 g1_interact.py listen            # 只检查每句话会触发哪套互动

listen 从标准输入读句子，可以直接打字，也可以把语音识别的结果接进来。
灵巧手的程序（dexhand_gesture.py、dexhand_hi.py）要在 S100 上的灵巧手目录里，
加 --no-hand 可以只用 G1，不叫灵巧手。

注意：
  * 击掌、拥抱、举手等动作会把手臂伸出去。运行前让 G1 周围至少留出 1 米空间，
    并把遥控器或 App 的急停放在手边。
  * G1 的手臂动作里只有“高位挥手”在这台机器人上实际运行过，其余还没有在真机上试过。
  * listen 模式开始执行后，每句话都会直接触发动作，没有逐次确认。先用不带 --execute 的方式
    检查关键词匹配，确认无误再加 --execute。
"""

import argparse
import random
import re
import sys
import time

from g1_common import (ACTIONS, BETWEEN_S, COUNTDOWN_S, DEFAULT_DOMAIN, DEFAULT_INTERFACE,
                       G1, HOLD_S, NotReady, countdown, hand_is_busy, run_hand, sleep,
                       start_hand, wait_hand)

HAND_HI = ["dexhand_hi.py", "--seconds", "10"]     # 灵巧手张开手保持 10 秒
SHOW = ("hello", "introduce", "love", "cheer", "bye")
UNKNOWN_LINE = "这个我还没有学会。可以试试：你好、比心、击掌、猜拳。"
THROWS = {"rock": "石头", "scissors": "剪刀", "paper": "布"}

ROUTINES = {}     # 名称 -> {"zh": 中文名, "keywords": (关键词…), "steps": [(步骤)…]}


def _routine(name, zh, keywords, steps):
    ROUTINES[name] = {"zh": zh, "keywords": keywords, "steps": steps}


_routine("hello", "打招呼", ("你好", "您好", "哈喽", "打招呼", "hello", "hi"), [
    ("say", "大家好，我是G1！"),
    ("hand_start", HAND_HI),
    ("action", "high_wave"),
    ("hand_wait",),
])
_routine("introduce", "介绍伙伴", ("伙伴", "介绍"), [
    ("say", "我是G1。这两位是我的伙伴：机器狗和灵巧手。"),
    ("hand_start", HAND_HI),
    ("say", "很高兴认识大家！"),
    ("action", "high_wave"),
    ("hand_wait",),
])
_routine("thanks", "谢谢", ("谢谢", "感谢"), [
    ("say", "谢谢大家！"),
    ("action", "face_wave"),
])
_routine("bye", "再见", ("再见", "拜拜", "下次见"), [
    ("say", "再见，下次见！"),
    ("action", "high_wave"),
])
_routine("wave", "挥手", ("挥手",), [("action", "high_wave")])
_routine("clap", "鼓掌", ("鼓掌", "拍手"), [("action", "clap")])
_routine("cheer", "庆祝", ("加油", "太棒", "厉害", "庆祝"), [
    ("say", "太棒了！"),
    ("action", "hands_up", 2.0),
    ("action", "clap"),
])
_routine("love", "比心", ("比心", "爱心", "比个心"), [
    ("say", "送你一颗心！"),
    ("action", "heart", 2.0),
])
_routine("right_heart", "单手比心", (), [
    ("say", "给你比个心！"),
    ("action", "right_heart", 2.0),
])
_routine("kiss", "飞吻", ("飞吻", "亲亲"), [
    ("say", "送你一个飞吻！"),
    ("action", "two_hand_kiss"),
])
_routine("high_five", "击掌", ("击掌", "击个掌"), [
    ("say", "来，击个掌！"),
    ("action", "high_five", 3.0),
])
_routine("hug", "拥抱", ("拥抱", "抱抱", "抱一个"), [
    ("say", "来，抱一个！"),
    ("action", "hug", 3.0),
])
_routine("handshake", "握手", ("握手", "认识你", "认识您"), [
    ("say", "很高兴认识你！"),
    ("action", "shake_hand", 3.0),
])
_routine("no", "拒绝", ("不要", "不行", "拒绝"), [
    ("say", "这个可不行。"),
    ("action", "reject", 2.0),
])
_routine("x_ray", "奥特曼光线", ("奥特曼", "光线"), [
    ("say", "奥特曼光线！"),
    ("action", "x_ray", 2.0),
])
_routine("rps", "猜拳（灵巧手出拳）", ("猜拳", "石头剪刀布", "剪刀石头布"), None)

# 一句话同时含多个关键词时，先匹配到的优先：把说法更具体的放在前面。
PRIORITY = ("rps", "love", "high_five", "hug", "handshake", "x_ray", "kiss", "clap", "no",
            "thanks", "bye", "introduce", "hello", "cheer", "wave")


def match_routine(text):
    """返回这句话对应的互动名称；没有匹配时返回 None。"""
    lowered = text.strip().lower()
    for name in PRIORITY:
        for word in ROUTINES[name]["keywords"]:
            if word.isascii():       # 英文关键词按整个单词匹配，免得匹配到别的单词里
                if re.search(rf"\b{re.escape(word)}\b", lowered):
                    return name
            elif word in lowered:
                return name
    return None


def describe_step(step):
    kind = step[0]
    if kind == "say":
        return f"说：“{step[1]}”"
    if kind == "action":
        action = ACTIONS[step[1]]
        later = f"，保持 {step[2]:g} 秒后放开手臂" if action["needs_release"] else ""
        return f"{action['zh']}（ExecuteAction {action['id']}）{later}"
    if kind == "hand_start":
        return "灵巧手在后台张开手打招呼"
    if kind == "hand_wait":
        return "等灵巧手做完"
    if kind == "hand":
        return "运行灵巧手程序：" + " ".join(step[1])
    if kind == "pause":
        return f"等 {step[1]:g} 秒"
    return str(step)


def print_routines():
    print(f"{'名称':14s} {'中文':16s} 触发的关键词")
    for name, routine in ROUTINES.items():
        print(f"{name:14s} {routine['zh']:16s} {'、'.join(routine['keywords']) or '（没有关键词）'}")


def print_plan(name):
    routine = ROUTINES[name]
    print(f"“{routine['zh']}”要做的事：")
    if routine["steps"] is None:
        print("  说：“我们来玩石头剪刀布！”")
        print("  说：“石头，剪刀，布！”，然后让灵巧手随机出石头、剪刀或布并保持")
        print("  告诉大家灵巧手出了什么，然后让灵巧手张开")
        return
    for index, step in enumerate(routine["steps"], start=1):
        print(f"  {index}. {describe_step(step)}")


def routine_has_motion(name):
    steps = ROUTINES[name]["steps"]
    return bool(steps) and any(step[0] == "action" for step in steps)


def play_rps(g1, use_hand=True):
    """G1 主持，灵巧手随机出一次拳。返回退出码。"""
    g1.say("我们来玩石头剪刀布！")
    if not use_hand:
        return 0
    if hand_is_busy():
        print("灵巧手正在被别的程序使用，这次不出拳。")
        g1.say("机械手现在正忙着，等一下再玩。")
        return 1
    throw = random.choice(sorted(THROWS))
    g1.say("石头，剪刀，布！")
    code, _ = run_hand(["dexhand_gesture.py", "pose", throw])
    if code != 0:
        g1.say("机械手现在不方便出拳。")
        return 1
    g1.say(f"机械手出了{THROWS[throw]}！")
    code, _ = run_hand(["dexhand_hi.py", "--seconds", "2"])
    return 0 if code == 0 else 1


def run_steps(g1, steps, use_hand=True):
    """按顺序执行一套互动的步骤。返回退出码：0 成功，1 中途失败。"""
    background = []
    interrupted = False
    try:
        for step in steps:
            kind = step[0]
            if kind == "say":
                g1.say(step[1])
            elif kind == "action":
                code, _ = g1.run_action(ACTIONS[step[1]], hold=step[2] if len(step) > 2 else HOLD_S)
                if code != 0:
                    print("动作没有成功，这套互动剩下的步骤不再做。")
                    return 1
            elif kind in ("hand", "hand_start"):
                if not use_hand:
                    continue
                if hand_is_busy():
                    print("灵巧手正在被别的程序使用，跳过灵巧手的步骤。")
                    continue
                if kind == "hand":
                    run_hand(step[1])
                else:
                    process = start_hand(step[1])
                    if process is not None:
                        background.append(process)
            elif kind == "hand_wait":
                for process in background:
                    wait_hand(process)
                background = []
            elif kind == "pause":
                sleep(step[1])
    except KeyboardInterrupt:
        # 后台的灵巧手程序会自己做完，做完时手是张开的，所以这里不等它
        interrupted = True
        raise
    finally:
        if not interrupted:
            for process in background:
                wait_hand(process)
    return 0


def run_routine(g1, name, use_hand=True):
    if ROUTINES[name]["steps"] is None:
        return play_rps(g1, use_hand)
    return run_steps(g1, ROUTINES[name]["steps"], use_hand)


def react(g1, names, args):
    """执行一套或几套互动。会动手臂的互动只倒计时一次。"""
    for name in names:
        print_plan(name)
    if not args.execute:
        print("加 --execute 才真正执行。")
        return 0
    if any(routine_has_motion(name) for name in names):
        g1.require_ready("这套动作")
        countdown(COUNTDOWN_S)
    for index, name in enumerate(names):
        if index:
            sleep(BETWEEN_S)
        if run_routine(g1, name, use_hand=not args.no_hand):
            return 1
    return 0


def listen(g1, args):
    """逐行读入句子，按关键词做对应的互动。"""
    ready_after = 0.0
    for line in sys.stdin:
        text = line.strip()
        if not text:
            continue
        if text.lower() in ("exit", "quit", "退出"):
            break
        name = match_routine(text)
        if name is None:
            print(f"没有匹配的互动：{text}")
            if args.execute and args.reply:
                g1.say(UNKNOWN_LINE)
            continue
        print(f"“{text}” → {name}（{ROUTINES[name]['zh']}）", flush=True)
        if not args.execute:
            print_plan(name)
            continue
        if time.monotonic() < ready_after:
            print("离上一套互动太近，这句先不做。")
            continue
        try:
            if routine_has_motion(name):
                g1.require_ready("这套动作")
            run_routine(g1, name, use_hand=not args.no_hand)
        except NotReady as error:
            print(f"没有执行：{error}")
            continue          # 没有真正做动作，不占用冷却时间
        ready_after = time.monotonic() + args.cooldown
    return 0


def build_parser():
    parser = argparse.ArgumentParser(description="宇树 G1：成套的互动（默认只打印计划）")
    # 连接选项和 --no-hand 定义在每个子命令里，所以要写在子命令后面，例如 `react hello --no-hand`
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--interface", default=DEFAULT_INTERFACE,
                        help=f"接 G1 的网卡名（默认 {DEFAULT_INTERFACE}）")
    common.add_argument("--domain", type=int, default=DEFAULT_DOMAIN, help="DDS 域")
    common.add_argument("--peer", default=None, help="组播不通时，指定单播发现的对端 IP")
    common.add_argument("--address", default=None,
                        help="指定 DDS 绑定的本机 IP；默认自动选网卡上 192.168.123.x 的地址")
    common.add_argument("--no-hand", action="store_true", help="只用 G1，不叫灵巧手配合")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("list", help="列出所有互动和触发它们的关键词")

    reacting = sub.add_parser("react", help="做一套互动", parents=[common])
    reacting.add_argument("names", nargs="+", metavar="name", help="互动的名称，可以写多个")
    reacting.add_argument("--execute", action="store_true", help="真正让 G1 动")

    showing = sub.add_parser("show", help="按顺序表演一整套", parents=[common])
    showing.add_argument("--execute", action="store_true", help="真正让 G1 动")

    hearing = sub.add_parser("listen", help="逐行读入句子，按关键词做对应的互动", parents=[common])
    hearing.add_argument("--execute", action="store_true", help="真正让 G1 动")
    hearing.add_argument("--cooldown", type=float, default=3.0, help="两套互动之间至少隔几秒（默认 3）")
    hearing.add_argument("--reply", action="store_true", help="听到没有匹配的话时，让 G1 说明可以怎么说")
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "list":
        print_routines()
        return 0
    names = {"show": SHOW}.get(args.command, getattr(args, "names", []))
    unknown = [name for name in names if name not in ROUTINES]
    if unknown:
        print("不认识的互动：" + "、".join(unknown) + "。运行 `g1_interact.py list` 查看名称。")
        return 2

    try:
        g1 = G1.connect(args.interface, args.domain, args.peer, args.address)
    except (RuntimeError, OSError) as error:
        print(f"错误：连接 G1 失败：{error}")
        return 2
    try:
        if args.command == "listen":
            return listen(g1, args)
        return react(g1, names, args)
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
