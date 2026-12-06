#!/usr/bin/env python3
"""机器狗和灵巧手之间的桥：狗一听到有人说话，就让灵巧手做出反应。

本服务运行在机器狗上，做两件事：

1. 监听狗识别到的话，把每句话交给 S100 上 BPU 里的 Qwen3-0.6B（程序 bpu_brain.py）。
   模型生成回答，由狗播报出来；每次调用模型约 6 秒；同时让灵巧手举着张开的手打招呼，狗做一段预置表演。
   如果这句话里说到猜拳，模型还决定出什么拳：狗播报模型的回答和出拳结果，
   同时让灵巧手摆出这个拳。为了让模型成为唯一的回答来源，服务运行期间会关闭狗自带的
   聊天功能，退出时再恢复。
2. 提供工具服务（http://192.168.127.2:18080/mcp），狗的自带智能体可以调用 dexhand_throw 让灵巧手出拳。

在机器狗上以 vbot 身份运行：
    python3 dexhand_mcp.py               # 启动服务（占用这个终端）
    python3 dexhand_mcp.py --no-react    # 启动服务，但不对说话做出反应
    python3 dexhand_mcp.py --keep-chat  # 启动服务，但保留狗自带的聊天功能
    python3 dexhand_mcp.py --check       # 只检查到 S100 的连接，不启动服务
"""

import json
import random
import re
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import vbot_walk as walk

HOST = "192.168.127.2"
PORT = 18080
PATH = "/mcp"
AORTA = walk.AORTA                      # 狗上的命令行工具，用来订阅语音事件和播报
aorta_env = walk.aorta_env
AGENT_REFRESH_URL = ("http://192.168.127.10:8787/api/admin/extensions/vbot-mcp/http/servers/refresh"
                     "?workingDir=/app/vbot-agent-harness")
REFRESH_TRIES = 12                              # 开机后通知智能体的尝试次数
REFRESH_INTERVAL_S = 10                         # 每次尝试的间隔
S100 = "root@10.20.40.49"                       # S100 的 Wi-Fi 地址，由路由器分配，可能会变
SSH_KEY = "/userdata/vbot/.ssh/ddc_s100"        # 狗登录 S100 用的专用密钥
HAND_DIR = "/opt/dexrobot/pyzlg_dexhand-0.1.3"  # S100 上灵巧手程序所在目录
HOLD_SECONDS = 2                                # 手势保持多久再张开手
THROW_TIMEOUT_S = 90
GESTURES = {"rock": "石头", "scissors": "剪刀", "paper": "布"}

# ---- 听到有人说话时的反应 ----
REACT_COOLDOWN_S = 8                 # 两次反应之间至少间隔多久
HI_SECONDS = 8                       # 灵巧手摆出打招呼手势的时间
GREET_PRESET = "actions/RHYTHMIC_SWING.json"   # 有人说话时狗做的预置表演；设为 None 则狗不做表演
MIN_DANCE_BATTERY = 15               # 电量低于这个百分比时，不让狗做表演
RPS_WORDS = ("猜拳", "石头剪刀布", "剪刀石头布")  # 话里说到这些词时，改为请灵巧手出拳
RPS_LINE = "可以呀！不过我没有手，我来请机械手帮我出拳。"
SECONDS_PER_CHAR = 0.25                            # 估算狗说一句话要用多久：每个字约 0.25 秒
BRAIN_DIR = "/opt/ddc"                          # S100 上回答程序所在的目录
BRAIN_COMMAND = "cd /opt/ddc && python3 bpu_brain.py"   # 用 BPU 上的 Qwen3-0.6B 生成回答、决定出拳
BRAIN_TIMEOUT_S = 150       # BPU 上的模型每次要重新加载，一次调用约 6 秒；两个请求排队时更久
ANSWER_WITH_MODEL = True    # 让模型生成狗的回答，并关闭狗自带的聊天功能，免得两个声音同时回答
HAND_WORD = "机械手"         # 邀请猜拳时，回答里必须有这个词，否则改用固定的话
MOVES = {"ROCK": ("rock", "石头"), "PAPER": ("paper", "布"), "SCISSORS": ("scissors", "剪刀")}

HAND_LOCK = threading.Lock()         # 灵巧手一次只能做一件事


def log(text):
    sys.stderr.write("%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), text))

TOOLS = [
    {
        "name": "edu_echo",
        "description": "Return the message unchanged. No side effects.",
        "inputSchema": {
            "type": "object",
            "properties": {"message": {"type": "string"}},
            "required": ["message"],
            "additionalProperties": False,
        },
    },
    {
        "name": "edu_add",
        "description": "Add two numbers and return the result.",
        "inputSchema": {
            "type": "object",
            "properties": {"a": {"type": "number"}, "b": {"type": "number"}},
            "required": ["a", "b"],
            "additionalProperties": False,
        },
    },
    {
        "name": "dexhand_throw",
        "description": (
            "Let the robotic hand (a dexterous hand connected to the S100 board) throw a "
            "rock-paper-scissors gesture on the robot's behalf. The hand shows the gesture "
            "for two seconds and then opens. Use this whenever someone asks the robot to play "
            "rock-paper-scissors (猜拳, 石头剪刀布) or to show rock, scissors or paper. "
            "Returns the gesture the hand showed."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "gesture": {
                    "type": "string",
                    "enum": ["random", "rock", "scissors", "paper"],
                    "description": "rock, scissors or paper when the person asked for one; random otherwise",
                }
            },
            "required": [],
            "additionalProperties": False,
        },
    },
]


def throw_hand(gesture):
    """让灵巧手出一个手势再张开。灵巧手正在打招呼时，等它做完。"""
    with HAND_LOCK:
        return throw_now(gesture)


def throw_now(gesture):
    """让灵巧手出一个手势再张开。返回实际出的手势名称。"""
    if gesture not in GESTURES:
        gesture = random.choice(sorted(GESTURES))
    # 灵巧手正在握着东西时不能摆手势（会让它松手），所以先确认没有抓取程序在运行
    remote = (
        f"cd {HAND_DIR} && "
        "if pgrep -f '[d]exhand_grasp.py' >/dev/null; then echo 'the hand is holding something' >&2; exit 3; fi && "
        f"python3 dexhand_gesture.py pose {gesture} && sleep {HOLD_SECONDS} && "
        "python3 dexhand_gesture.py pose paper"
    )
    try:
        done = subprocess.run(
            ["ssh", "-i", SSH_KEY, "-o", "BatchMode=yes", "-o", "ConnectTimeout=10",
             "-o", "StrictHostKeyChecking=accept-new", S100, remote],
            capture_output=True, text=True, timeout=THROW_TIMEOUT_S, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        raise RuntimeError("the hand did not finish in time") from None
    if done.returncode != 0:
        detail = (done.stderr or done.stdout).strip().splitlines()
        raise RuntimeError("the hand could not throw: " + (detail[-1] if detail else f"exit {done.returncode}"))
    return gesture


def start_hand_hi(seconds=HI_SECONDS):
    """让灵巧手举着张开的手打招呼，不等它做完。灵巧手正忙时返回 False。"""
    if not HAND_LOCK.acquire(blocking=False):
        log("灵巧手正忙，这次不打招呼")
        return False

    def run():
        try:
            done = subprocess.run(
                ["ssh", "-i", SSH_KEY, "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", S100,
                 f"cd {HAND_DIR} && python3 dexhand_hi.py --seconds {seconds}"],
                capture_output=True, text=True, timeout=seconds + 40, stdin=subprocess.DEVNULL)
            if done.returncode != 0:
                lines = (done.stderr or done.stdout).strip().splitlines()
                log(f"灵巧手打招呼没有完成（退出码 {done.returncode}）："
                    + (lines[-1] if lines else "没有输出"))
        except (subprocess.SubprocessError, OSError) as error:
            log(f"灵巧手打招呼没有完成：{error}")
        finally:
            HAND_LOCK.release()

    threading.Thread(target=run, daemon=True).start()
    return True


def dog_performs():
    """让狗做一段预置表演。做不了时（电量低、充电中、被拒绝）只记下原因。"""
    percent = walk.field(walk.read_topic("/bms_state"), "soc_percent")
    if GREET_PRESET is None:
        return
    if float(percent) < MIN_DANCE_BATTERY:
        log(f"电量只有 {float(percent):g}%，不让狗做表演")
        return
    goal = {"source": "ddc-hackthon", "input_type": "DagPresetRef",
            "input": {"relative_path": GREET_PRESET, "template_args": []}}
    result = walk.send_goal(goal, {})
    if result["status"] != "SUCCEEDED":
        log(f"狗的表演没有完成（{result['status']}）" + (f"：{result['error']}" if result["error"] else ""))
    else:
        log(f"狗做完了表演 {GREET_PRESET}")


def speak(text):
    """让狗用语音说一句话。不等它说完。"""
    body = json.dumps({"target_state": 1, "mode": 1, "human_language_text": text}, ensure_ascii=False)
    done = subprocess.run([AORTA, "service", "call", "/speech/set_speak", body, "--timeout", "5"],
                          env=aorta_env(), capture_output=True, text=True, timeout=20,
                          stdin=subprocess.DEVNULL)
    if "status: SUCCESS" not in done.stdout + done.stderr:
        raise RuntimeError("狗没有接受播报请求：" + " ".join((done.stdout + done.stderr).split())[:200])


_tts_events = []             # 最近的语音播放事件：[(类型, 这句话的文字)]
_tts_lock = threading.Lock()
_tts_signal = threading.Event()


def note_tts_event(kind, text):
    """记下一条语音播放事件（由监听线程调用）。"""
    with _tts_lock:
        _tts_events.append((kind, text))
        del _tts_events[:-40]
    _tts_signal.set()


def speak_and_wait(text):
    """让狗说一句话，等它差不多说完再返回。

    狗上的语音是排队播放的，连着说两句之前要等前一句播完。"播放完成"事件发出得很晚，
    不能用它来判断，所以这里只确认这句话已经开始播放，再按字数估算播放时间。
    等不到开始播放的事件时（比如监听没有运行），按估算时间等待后照样返回。
    """
    with _tts_lock:
        _tts_events.clear()
    speak(text)
    seconds = SECONDS_PER_CHAR * len(text) + 1.0      # 估算的播放时间
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:                # 等这句话开始播放
        _tts_signal.wait(0.5)
        _tts_signal.clear()
        with _tts_lock:
            started = any(kind == "TtsStartEvent" and spoken == text for kind, spoken in _tts_events)
        if started:
            break
    time.sleep(seconds)


def ask_model(text, want_move):
    """把听到的话交给 S100 上 BPU 里的 Qwen3-0.6B，返回 (回答, 出的拳)。

    回答用来让狗说出来。没有要求出拳，或者模型没有给出有效的拳时，出的拳是 None。
    模型整体调用失败时抛出 RuntimeError。
    """
    command = ["ssh", "-i", SSH_KEY, "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", S100,
               BRAIN_COMMAND + (" rps" if want_move else "")]
    try:
        done = subprocess.run(command, input=text, capture_output=True, text=True, timeout=BRAIN_TIMEOUT_S)
    except (subprocess.SubprocessError, OSError) as error:
        raise RuntimeError(f"连不上 S100 上的模型：{error}") from None
    if done.returncode != 0:
        lines = (done.stderr or done.stdout).strip().splitlines()
        raise RuntimeError("S100 上的模型没有返回结果："
                           + (lines[-1] if lines else f"退出码 {done.returncode}"))
    say, move = None, None
    for line in done.stdout.splitlines():
        if line.startswith("SAY "):
            say = line[4:].strip()
        elif line.startswith("MOVE "):
            move = line[5:].strip()
    return say, move if move in MOVES else None


def speech_control(request_type, enable=False):
    """调用狗的语音策略接口，返回调用之后聊天功能是否开启。"""
    body = json.dumps({"request_type": request_type, "enable": enable, "mode": 0})
    done = subprocess.run([AORTA, "service", "call", "/speech_control", body, "--timeout", "5"],
                          env=aorta_env(), capture_output=True, text=True, timeout=20,
                          stdin=subprocess.DEVNULL)
    output = done.stdout + done.stderr
    if "status: SUCCESS" not in output:
        raise RuntimeError("狗没有接受语音策略请求：" + " ".join(output.split())[:200])
    found = re.search(r"chat_function_status:\s*(\w+)", output)
    return bool(found and found.group(1) == "true")


_chat_closed_by_us = False


def take_over_answers():
    """关闭狗自带的聊天功能，之后由模型来回答。原来就是关着的，退出时不用恢复。"""
    global _chat_closed_by_us
    if speech_control(4, enable=False):   # 4 = 闲聊（聊天）的开关，由 enable 决定开还是关
        raise RuntimeError("没能关闭狗自带的聊天功能")
    _chat_closed_by_us = True
    log("已关闭狗自带的聊天功能，接下来由 S100 上 BPU 里的 Qwen3-0.6B 回答")


def give_back_answers():
    """服务退出前，把狗自带的聊天功能恢复成开启。"""
    global _chat_closed_by_us
    if not _chat_closed_by_us:
        return
    _chat_closed_by_us = False
    try:
        speech_control(4, enable=True)
        log("已恢复狗自带的聊天功能")
    except (RuntimeError, subprocess.SubprocessError, OSError) as error:
        log(f"没能恢复狗自带的聊天功能：{error}")


_last_reaction = 0.0
_reacting = False


def react(text):
    """狗识别到一句完整的话之后做的事。上一件事还没做完时，新说的话不重复触发。"""
    global _last_reaction, _reacting
    now = time.monotonic()
    if _reacting or now - _last_reaction < REACT_COOLDOWN_S:
        return
    _last_reaction, _reacting = now, True

    def run():
        global _reacting
        try:
            playing = any(word in text for word in RPS_WORDS)
            log("有人要猜拳：交给 S100 上的模型决定" if playing else "有人说话：交给 S100 上的模型回答")
            try:
                reply, move = ask_model(text, playing)
            except RuntimeError as error:
                log(f"模型不可用：{error}")
                reply, move = None, None
            if playing:
                if reply is None or HAND_WORD not in reply:
                    reply = RPS_LINE          # 模型没有提到机械手时，用固定的话
                if move is None:
                    move = random.choice(sorted(MOVES))
                    log(f"模型没有给出有效的拳，改为随机出 {move}")
                gesture, name = MOVES[move]
                speak_and_wait(reply)
                log(f"模型出 {name}：狗播报，灵巧手出拳")
                speak(f"机械手出了{name}！")
                throw_hand(gesture)
                log("灵巧手出拳完成")
            else:
                start_hand_hi()
                if reply:
                    speak_and_wait(reply)
                dog_performs()

        finally:
            _reacting = False

    threading.Thread(target=run, daemon=True).start()


VOICE_FIELDS = ("payload_type", "text", "is_final", "is_reject")


def voice_events(lines):
    """从语音事件的文本输出里，逐条取出事件类型和用到的字段。"""
    fields = {}
    for line in lines:
        line = line.strip()
        if line.startswith("--- Message"):
            if fields:
                yield fields.get("payload_type"), fields
            fields = {}
            continue
        key, separator, value = line.partition(":")
        if separator and key in VOICE_FIELDS:
            fields[key] = value.strip().strip(",")


def unquote(value):
    """命令行输出里的字符串是带引号、用 \\u 转义的，这里还原成普通文字。"""
    if not value:
        return None
    try:
        return json.loads(value)
    except ValueError:
        return value.strip('"')


def spoken_text(fields):
    """一句话的文字。没听清而被放弃的，或者不是完整的一句话时，返回 None。"""
    if (fields.get("payload_type") != "AsrEvent" or fields.get("is_final") != "true"
            or fields.get("is_reject") == "true" or not fields.get("text")):
        return None
    try:
        return json.loads(fields["text"])
    except ValueError:
        return fields["text"].strip('"')


def final_texts(lines):
    """从语音事件的文本输出里，逐条取出识别完成的那句话。没听清而放弃的不算。"""
    for _, fields in voice_events(lines):
        text = spoken_text(fields)
        if text:
            yield text


_speech_process = None   # 当前用来订阅语音事件的命令行进程


def stop_speech_subscription():
    """结束订阅语音事件的进程。服务退出时调用，免得留下没人读的订阅进程。"""
    process = _speech_process
    if process is not None and process.poll() is None:
        process.terminate()


def watch_speech(on_final_text):
    """持续订阅狗的语音事件，每识别到一句完整的话，就调用 on_final_text(文字)。"""
    global _speech_process
    while True:
        try:
            # 消息正文在标准输出里，每条消息的分隔线却在错误输出里，所以两个流要合并后再解析
            process = subprocess.Popen([AORTA, "topic", "echo", "/voice/event"], env=aorta_env(),
                                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                       text=True, bufsize=1, stdin=subprocess.DEVNULL)
            _speech_process = process
            for kind, fields in voice_events(process.stdout):
                if kind in ("TtsStartEvent", "TtsPlaybackCompleteEvent"):
                    note_tts_event(kind, unquote(fields.get("text")))
                text = spoken_text(fields)
                if text:
                    log("听到一句完整的话")
                    on_final_text(text)
                elif kind == "WakeUpEvent":
                    log("听到唤醒词")
                elif kind == "AsrEvent" and fields.get("is_final") == "true":
                    log("听到一句话，但没有听清，不触发")
            process.wait()
            _speech_process = None
        except OSError as error:
            log(f"订阅语音事件失败：{error}")
        time.sleep(3)  # 订阅意外断开后，稍等再重新订阅


def call_tool(name, arguments):
    """执行一个工具，返回 MCP 的工具结果。"""
    try:
        if name == "edu_echo":
            payload = {"message": arguments["message"]}
        elif name == "edu_add":
            payload = {"value": arguments["a"] + arguments["b"]}
        elif name == "dexhand_throw":
            shown = throw_hand(arguments.get("gesture", "random"))
            payload = {"gesture": shown, "gesture_zh": GESTURES[shown]}
        else:
            raise LookupError(f"unknown tool: {name}")
    except Exception as error:  # 工具执行失败要报告给智能体，而不是让整个请求失败
        return {"content": [{"type": "text", "text": json.dumps({"error": str(error)}, ensure_ascii=False)}],
                "isError": True}
    return {"content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}],
            "isError": False}


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        if self.path.split("?")[0] != PATH:
            return self.reply(404, {"error": "not found"})
        try:
            request = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        except ValueError:
            return self.reply(400, {"jsonrpc": "2.0", "id": None,
                                    "error": {"code": -32700, "message": "Parse error"}})

        if not isinstance(request, dict):
            return self.reply(400, {"jsonrpc": "2.0", "id": None,
                                    "error": {"code": -32600, "message": "Invalid Request"}})
        if "id" not in request:            # 通知：返回 202 和空正文
            return self.reply(202, None)

        reply = {"jsonrpc": "2.0", "id": request["id"]}
        method, params = request.get("method"), request.get("params") or {}
        self.note("%s%s" % (method, " " + str(params.get("name")) if method == "tools/call" else ""))
        if method == "initialize":
            reply["result"] = {
                "protocolVersion": params.get("protocolVersion") or "2025-06-18",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "ddc-dexhand", "version": "1.0"},
            }
        elif method == "ping":
            reply["result"] = {}
        elif method == "tools/list":
            reply["result"] = {"tools": TOOLS}
        elif method == "tools/call":
            try:
                name = params["name"]
                arguments = params.get("arguments") or {}
                if name not in {tool["name"] for tool in TOOLS}:
                    raise LookupError(f"unknown tool: {name}")
                if not isinstance(arguments, dict):
                    raise TypeError("arguments must be an object")
            except (KeyError, LookupError, TypeError) as error:
                reply["error"] = {"code": -32602, "message": f"Invalid params: {error}"}
            else:
                reply["result"] = call_tool(name, arguments)
        else:
            reply["error"] = {"code": -32601, "message": f"Method not found: {method}"}
        return self.reply(200, reply)

    def do_GET(self):
        # 本服务不提供服务端推送流
        self.reply(405, {"error": "method not allowed"})

    def reply(self, status, body):
        data = b"" if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        if body is not None:
            self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if data:
            self.wfile.write(data)

    def log_message(self, format, *args):
        pass

    def note(self, text):
        log(text)


def check_s100():
    """检查狗能不能免密登录 S100，并看到灵巧手程序。"""
    command = ["ssh", "-i", SSH_KEY, "-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
               S100, f"test -f {HAND_DIR}/dexhand_gesture.py && echo hand-script-ok"]
    done = subprocess.run(command, capture_output=True, text=True, timeout=20, stdin=subprocess.DEVNULL)
    if done.returncode != 0 or "hand-script-ok" not in done.stdout:
        print("无法通过 SSH 使用 S100 上的灵巧手：" + (done.stderr.strip() or f"退出码 {done.returncode}"))
        return 1
    print("可以免密登录 S100，灵巧手程序在")
    return 0


def ask_agent_to_refresh():
    """通知狗的智能体重新发现工具。

    开机时智能体的接口可能比本服务晚启动，所以有间隔地重试，但次数有上限。
    通知不到也不影响本服务运行，之后可以手动刷新。
    """
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for attempt in range(REFRESH_TRIES):
        try:
            request = urllib.request.Request(AGENT_REFRESH_URL, method="POST", data=b"")
            with opener.open(request, timeout=10) as response:
                if 200 <= response.status < 300:
                    print("已通知狗的智能体重新发现工具", flush=True)
                    return True
        except (urllib.error.URLError, OSError, ValueError) as error:
            reason = error
        time.sleep(REFRESH_INTERVAL_S)
    print(f"没能通知狗的智能体重新发现工具（{reason}）。工具服务照常运行，可以稍后手动刷新", flush=True)
    return False


def main():
    if "--check" in sys.argv[1:]:
        return check_s100()
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} 工具服务已启动：http://{HOST}:{PORT}{PATH}（Ctrl+C 停止）",
          flush=True)
    threading.Thread(target=ask_agent_to_refresh, daemon=True).start()
    if "--no-react" not in sys.argv[1:]:
        threading.Thread(target=watch_speech, args=(react,), daemon=True).start()
        log("已开始监听：有人对狗说话时，灵巧手会打招呼")
        if ANSWER_WITH_MODEL and "--keep-chat" not in sys.argv[1:]:
            try:
                take_over_answers()
            except (RuntimeError, subprocess.SubprocessError, OSError) as error:
                log(f"没有接管狗的回答，狗自带的聊天功能保持原样：{error}")
    def stop(signum, frame):
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, stop)   # 被停止时也要走下面的清理
    try:
        server.serve_forever()
    except (KeyboardInterrupt, SystemExit):
        pass
    finally:
        stop_speech_subscription()
        give_back_answers()
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
