#!/usr/bin/env python3
"""VBOT 机器狗的固定路线：向前走 5 步，原地转 180°，再向前走 5 步，回到起点。

狗的"向前走"自己不会保持方向，走出来的是弧线。所以脚本边走边读狗的里程数据：
每走一小段就停下来，对照目标点把方向摆正；走到目标点后，再把机身摆到指定的朝向。

在机器狗上以 vbot 身份运行（SSH 登录后）：
    python3 vbot_walk.py            # 做执行前检查并打印路线，不发送
    python3 vbot_walk.py --execute  # 真正执行，机器狗会动

运行前：拔掉充电器，把机器狗放在空旷平整的地面上，前后各留出 1.5 米以上。
停止：按 Ctrl+C 会请求取消当前动作；需要立即停下时，请使用机器狗的物理急停开关。
"""

import argparse
import json
import math
import os
import re
import signal
import subprocess
import sys
import tempfile
import time

AORTA = "/opt/vita/aorta/bin/aorta"
SESSION_CONFIG = "/opt/vita/aorta/edu/edu_session.json5"
ACTION = "/rcp/execute_task"

# ---- 固定路线 ----
STEPS = 5             # 每一段走几步
STEP_LENGTH_M = 0.2   # 一步按多少米计算。运动接口只按米计，不按步计
TURN_DEG = 180.0      # 中间原地转向的角度
# -----------------

TURN_SIGN = 1                      # 转向的角度填正值时，狗朝朝向角增大的方向转。实测相反就改成 -1
SEGMENT_M = 0.5                    # 每走多远停下来校正一次方向
ARRIVE_TOLERANCE_M = 0.05          # 离目标点多近算到达
HEADING_TOLERANCE_RAD = math.radians(3.0)  # 方向偏差超过多少就转回去
MAX_ACTIONS_PER_LEG = 12           # 一段路最多做几个动作，防止来回修正停不下来
SETTLE_MS = 500                    # 不修正方向时，两个动作之间的停顿
NODE_TIMEOUT_MS = 60000            # 单个动作在任务里最多等多久
TOPIC_TIMEOUT_S = 15               # 读取一条状态最多等多久
ACTION_TIMEOUT_S = 120             # 单个动作最多等多久
ROUTE_TIMEOUT_S = 240              # 不修正方向时，整个任务最多等多久
LOW_BATTERY_PERCENT = 20           # 电量低于这个值时提醒

ROUTE_LABELS = {
    "walk_out": "向前走出",
    "turn_180": "原地转向",
    "walk_back": "向前走回",
}


def aorta_env():
    """非交互 SSH 里没有加载狗的环境，这里按官方说明补上命令行工具需要的两项。"""
    env = dict(os.environ)
    env["PATH"] = os.path.dirname(AORTA) + os.pathsep + env.get("PATH", "")
    env["ZENOH_SESSION_CONFIG_URI"] = SESSION_CONFIG
    env["TERM"] = "dumb"
    return env


def read_topic(topic, count=1):
    """读取几条话题消息，返回文本。读不到就报错。"""
    command = [AORTA, "topic", "echo", topic, "--count", str(count)]
    try:
        done = subprocess.run(command, env=aorta_env(), capture_output=True, text=True,
                              timeout=TOPIC_TIMEOUT_S + 5)
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"读取 {topic} 超时，没有收到数据") from None
    if done.returncode != 0:
        raise RuntimeError(f"读取 {topic} 失败（退出码 {done.returncode}）")
    return done.stderr + done.stdout


def field(text, key):
    """取文本里最后一个 `key: value` 的值，没有这个字段就报错。"""
    found = re.findall(r"^\s*" + re.escape(key) + r":\s*([^,\n]+)", text, re.M)
    if not found:
        raise RuntimeError(f"状态数据里没有 {key} 这一项")
    return found[-1].strip().strip('"')


def block(text, name):
    """取文本里 `name: { ... }` 这一段里的数值字段。"""
    found = re.search(re.escape(name) + r":\s*\{(.*?)\}", text, re.S)
    if not found:
        raise RuntimeError(f"状态数据里没有 {name} 这一项")
    return {key: float(value) for key, value in re.findall(r"(\w+):\s*(-?[\d.]+)", found.group(1))}


def wrap(angle_rad):
    """把角度换算到 -180° 到 180° 之间。"""
    return (angle_rad + math.pi) % (2 * math.pi) - math.pi


def read_pose():
    """读取机身在狗的里程坐标系里的位置 (x, y) 和朝向（弧度）。"""
    text = read_topic("/odometry")
    position = block(text, "body_position_in_map")
    q = block(text, "body_orientation_in_map")
    yaw = math.atan2(2 * (q["w"] * q["z"] + q["x"] * q["y"]), 1 - 2 * (q["y"] ** 2 + q["z"] ** 2))
    return position["x"], position["y"], yaw


def check_ready(needs_odometry):
    """执行前检查。通过时返回电量百分比。

    检查运控心跳在推进、站立且空闲、没有连着充电器；需要修正方向时，还检查里程数据在正常跟踪。
    """
    status = read_topic("/locomotion/status", count=2)
    beats = re.findall(r"^\s*heartbeat_seq:\s*(\d+)", status, re.M)
    if len(beats) < 2 or beats[0] == beats[-1]:
        raise RuntimeError("运控心跳没有推进，先确认机器狗已经开机并完成启动")
    posture, motion = field(status, "posture"), field(status, "motion")
    if posture != "STANDING" or motion != "IDLE":
        raise RuntimeError(f"机器狗现在不是“站立且空闲”（posture={posture}, motion={motion}），"
                           "先让它站稳并停止其它任务再运行")

    battery = read_topic("/bms_state")
    if field(battery, "is_charger_connected") == "true":
        raise RuntimeError("充电器还连着。机器狗会拒绝所有身体运动任务，请先拔掉充电器")

    if needs_odometry:
        state = field(read_topic("/slam/status"), "odom_status")
        if state != "2":
            raise RuntimeError(f"狗的里程数据没有在正常跟踪（odom_status={state}），不能用来修正方向。"
                               "稍等片刻再试，或者加 --no-correction 按原方式走")
        read_pose()
    return float(field(battery, "soc_percent"))


def node(node_id, depends_on, command, wait_ms=0):
    return {"id": node_id, "dependencies": depends_on, "wait_time_ms": wait_ms,
            "execution_timeout_ms": NODE_TIMEOUT_MS, "lifecycle": "NORMAL",
            "command_type": "BaseActionCommand", "command": command}


def goal_of(nodes, task_id):
    return {"source": "ddc-hackthon", "input_type": "DagSpec", "input": {
        "task_id": task_id, "priority": 0, "skip_batch_pre_check": False, "requires_static": False,
        "required_resources": ["LEGS"], "optional_resources": [], "nodes": nodes}}


def action_goal(node_id, command):
    """只有一个动作的任务。"""
    return goal_of([node(node_id, [], command)], "ddc_%s_%d" % (node_id, time.time_ns()))


def route_goal(distance_m, angle_rad, task_id):
    """不修正方向的走法：走、转、走排成一条链，后一个等前一个完成后才开始。"""
    return goal_of([
        node("walk_out", [], {"method": "MOVE_FORWARD", "distance_m": distance_m}),
        node("turn_180", ["walk_out"], {"method": "ROTATE", "angle_rad": angle_rad}, SETTLE_MS),
        node("walk_back", ["turn_180"], {"method": "MOVE_FORWARD", "distance_m": distance_m}, SETTLE_MS),
    ], task_id)


def track(state, labels, line):
    """从命令行工具的输出里记下任务编号、结束状态、已完成的动作和错误原因。"""
    def found(pattern):
        match = re.search(pattern, line)
        return match.group(1) if match else None

    goal_id = found(r"^Goal ID:\s*(\S+)")
    secret = found(r"^Goal Secret:\s*(\S+)")
    status = found(r"^Status:\s*(\S+)")
    node_done = found(r"^Message: Node completed:\s*(\S+)")
    message = found(r"^Message:\s*(\{.*\})\s*$")
    if goal_id:
        state["goal_id"] = goal_id
    if secret:
        state["secret"] = secret
    if status:
        state["status"] = status
    if node_done:
        state["completed"].append(node_done)
        print(f"  已完成：{labels.get(node_done, node_done)}")
    if message:
        try:
            data = json.loads(message)
        except ValueError:
            return
        error = data.get("error")
        if error:
            code = data.get("taskError", {}).get("code", "")
            state["error"] = f"{error}（{code}）" if code else error


def cancel_goal(state):
    """请求取消任务，并等机器狗报告结束状态。"""
    if not (state["goal_id"] and state["secret"]):
        print("  任务还没有被受理，不需要取消")
        return
    ids = ["--goal-id", state["goal_id"], "--goal-secret", state["secret"], ACTION]
    subprocess.run([AORTA, "action", "cancel"] + ids, env=aorta_env(),
                   capture_output=True, text=True, timeout=TOPIC_TIMEOUT_S)
    try:
        done = subprocess.run([AORTA, "action", "wait"] + ids + ["--timeout", "30"], env=aorta_env(),
                              capture_output=True, text=True, timeout=40)
        statuses = re.findall(r"^Status:\s*(\S+)", done.stderr + done.stdout, re.M)
    except subprocess.TimeoutExpired:
        statuses = []
    if statuses:
        print(f"  机器狗报告的任务状态：{statuses[-1]}")
    else:
        print("  没有等到结束状态，请到现场确认机器狗已经停下")


def send_goal(goal, labels, verbose=False):
    """发送任务并等到结束，返回任务编号、结束状态、已完成的动作和错误原因。

    命令行工具在任务被拒绝时也返回退出码 0，所以结果一律从它的输出里读。
    """
    with tempfile.TemporaryDirectory() as workdir:
        goal_file = os.path.join(workdir, "goal.json")
        with open(goal_file, "w") as handle:
            json.dump(goal, handle)
        process = subprocess.Popen(
            [AORTA, "action", "send", "--json", "@" + goal_file, ACTION],
            env=aorta_env(), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, bufsize=1)
        state = {"goal_id": None, "secret": None, "status": None, "completed": [], "error": None}
        try:
            for line in process.stdout:
                line = line.rstrip()
                if verbose:
                    print("  " + line)
                track(state, labels, line)
            process.wait()
        except (KeyboardInterrupt, TimeoutError):
            print("\n正在请求取消任务…")
            process.kill()
            process.wait()
            cancel_goal(state)
            raise
    return state


def submit(goal, labels, timeout_s, verbose=False):
    """发送任务并等到结束。没有成功完成时抛出 RuntimeError，原因来自机器狗。"""
    signal.alarm(timeout_s)
    try:
        result = send_goal(goal, labels, verbose)
    finally:
        signal.alarm(0)
    if result["status"] != "SUCCEEDED" or sorted(result["completed"]) != sorted(labels):
        reason = f"：{result['error']}" if result["error"] else ""
        raise RuntimeError(f"任务没有完成（状态 {result['status']}）{reason}")


def rotate(angle_rad):
    """原地转 angle_rad 弧度，并核对实际转向是否和预期同向。"""
    before = read_pose()[2]
    submit(action_goal("turn", {"method": "ROTATE", "angle_rad": TURN_SIGN * angle_rad}),
           {"turn": f"原地转 {math.degrees(angle_rad):+.1f}°"}, ACTION_TIMEOUT_S)
    change = wrap(read_pose()[2] - before)
    if angle_rad * change < 0 and abs(change) > HEADING_TOLERANCE_RAD:
        raise RuntimeError("机器狗实际转向的方向和这个脚本假设的相反，路线已停止。"
                           "请把脚本里的 TURN_SIGN 改成 -1 后再运行")


def move_forward(distance_m):
    submit(action_goal("move", {"method": "MOVE_FORWARD", "distance_m": distance_m}),
           {"move": f"向前走 {distance_m:.2f} 米"}, ACTION_TIMEOUT_S)


def turn_to(heading):
    """原地转到指定朝向，转到偏差在容差以内为止。"""
    for _ in range(3):
        turn = wrap(heading - read_pose()[2])
        if abs(turn) <= HEADING_TOLERANCE_RAD:
            return
        rotate(turn)


def walk_to(target, final_heading):
    """分段走到目标点：每走一段就对照目标点修正方向，到达后把机身摆到 final_heading。"""
    for _ in range(MAX_ACTIONS_PER_LEG):
        x, y, yaw = read_pose()
        remaining = math.hypot(target[0] - x, target[1] - y)
        if remaining <= ARRIVE_TOLERANCE_M:
            break
        turn = wrap(math.atan2(target[1] - y, target[0] - x) - yaw)
        if abs(turn) > HEADING_TOLERANCE_RAD:
            rotate(turn)
        move_forward(min(remaining, SEGMENT_M))
    else:
        raise RuntimeError(f"来回修正了很多次仍没能到达目标点，还差 {remaining:.2f} 米")

    turn_to(final_heading)


def walk_route(distance_m):
    """走出 distance_m，转身，再走回出发点。全程用里程数据修正方向。"""
    start_x, start_y, start_yaw = read_pose()
    back_heading = start_yaw + math.radians(TURN_DEG)
    far = (start_x + distance_m * math.cos(start_yaw), start_y + distance_m * math.sin(start_yaw))

    print("  第一段：向前走出")
    walk_to(far, start_yaw)
    print("  转身")
    turn_to(back_heading)
    print("  第二段：走回出发点")
    walk_to((start_x, start_y), back_heading)

    x, y, _ = read_pose()
    print(f"  离出发点 {math.hypot(x - start_x, y - start_y) * 100:.0f} 厘米")


def _interrupt(signum, frame):
    raise KeyboardInterrupt


def _expire(signum, frame):
    raise TimeoutError


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="向前走 5 步，原地转 180°，再向前走 5 步，回到起点")
    parser.add_argument("--execute", action="store_true",
                        help="真正发送任务并让机器狗运动。不带时只做检查并打印路线")
    parser.add_argument("--no-correction", action="store_true",
                        help="不读里程数据、不修正方向，只依次执行走、转、走。这样走会偏")
    parser.add_argument("--verbose", action="store_true", help="显示命令行工具的完整输出")
    args = parser.parse_args(argv)

    distance_m = STEPS * STEP_LENGTH_M
    print(f"路线：向前走 {STEPS} 步（{distance_m:g} 米）→ 原地转 {TURN_DEG:g}° → "
          f"向前走 {STEPS} 步（{distance_m:g} 米），回到起点")

    try:
        percent = check_ready(needs_odometry=not args.no_correction)
        print(f"执行前检查通过：站立且空闲，电量 {percent:g}%")
        if percent < LOW_BATTERY_PERCENT:
            print(f"注意：电量只有 {percent:g}%，运动途中可能因低电量被迫停下")
    except (RuntimeError, ValueError) as error:
        print(f"执行前检查没有通过：{error}")
        if args.execute:
            return 2

    if not args.execute:
        if args.no_correction:
            print("将要发送的任务：")
            print(json.dumps(route_goal(distance_m, math.radians(TURN_DEG), "ddc_walk_preview"),
                             ensure_ascii=False, indent=2))
        else:
            print(f"走法：每走一段（不超过 {SEGMENT_M:g} 米）就停下来，对照目标点修正方向；"
                  f"离目标点 {ARRIVE_TOLERANCE_M * 100:.0f} 厘米以内算到达")
        print("\n这是预览，没有发送。确认机器狗周围是空旷地面后，加 --execute 执行")
        return 0

    # SSH 连接断开或进程被终止时，也按“被中断”处理，先取消任务再退出
    signal.signal(signal.SIGTERM, _interrupt)
    signal.signal(signal.SIGHUP, _interrupt)
    signal.signal(signal.SIGALRM, _expire)
    print("机器狗即将开始运动。按 Ctrl+C 可以请求取消…")
    try:
        if args.no_correction:
            task_id = "ddc_walk_" + time.strftime("%Y%m%d_%H%M%S")
            submit(route_goal(distance_m, math.radians(TURN_DEG), task_id), ROUTE_LABELS,
                   ROUTE_TIMEOUT_S, args.verbose)
        else:
            walk_route(distance_m)
    except (KeyboardInterrupt, TimeoutError) as error:
        print("\n路线被中断，没有完成。请到现场确认机器狗的状态")
        return 130 if isinstance(error, KeyboardInterrupt) else 1
    except RuntimeError as error:
        print(f"\n路线没有完成：{error}")
        print("请到现场确认机器狗的状态，排除原因后再运行")
        return 1

    if args.no_correction:
        print("三个动作都已执行。这种走法不修正方向，机器狗可能已经偏离出发点")
    else:
        print("路线完成")
    return 0


if __name__ == "__main__":
    sys.exit(main())
