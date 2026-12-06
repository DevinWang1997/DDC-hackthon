#!/usr/bin/env python3
"""用 BPU 上的 Qwen3-0.6B 给机器狗生成回答，并在需要时决定猜拳出什么。

模型是编译到 BPU 上运行的 Qwen3-0.6B，由地平线的示例程序 basic_sample 执行。
这个示例程序每次启动都要重新加载模型（约 4 秒），只回答一个问题就退出，
而且提示词必须通过启动参数传入才能是多行的，所以每次调用大约需要 6 秒。
BPU 的内存只够同时加载一份模型，所以调用之间用文件锁排队。

用法：python3 bpu_brain.py [rps]      用户说的话从标准输入读入
输出：一行 "SAY <回答>"；带 rps 参数时，如果模型给出了出拳结果，再输出一行
      "MOVE <ROCK|PAPER|SCISSORS>"。

在 S100 上运行，模型环境的位置写在下面的常量里。
"""

import fcntl
import random
import re
import subprocess
import sys

RUNTIME = "/opt/swarmx/rps-bpu/oellm_runtime_s100"   # BPU 模型的运行环境
CONFIG = "../../configs/Qwen3_config/qwen3_0.6b_w8_config.json"   # 相对于运行环境里的 samples/basic 目录
LOCK_FILE = "/opt/ddc/bpu_brain.lock"                # 同一时刻只能有一个模型在运行
RUN_TIMEOUT_S = 120

# 一般说话：给出几段示范对话，让模型接着写下大头的回答
REPLY_PROMPT = """你是机器狗大头。你没有手，但可以请机械手朋友替你出拳。请用一句简短的中文口语回答客人。
客人：你好
大头：你好呀！
客人：你会做什么
大头：我会走路、做表演、陪人聊天，还能请机械手朋友帮我出拳！
客人：我们玩石头剪刀布吧
大头：好呀！我没有手，我来请机械手帮我出拳！
客人：{text}
大头："""

# 猜拳：一次推理同时给出回答和这一局出的拳。示范里的拳每次随机换一个
RPS_PROMPT = """你是机器狗大头。你没有手，但可以请机械手朋友替你出拳。客人邀请你猜拳时，你先用一句简短的中文口语回答，然后在下一行写出这一局请机械手出的拳。
客人：我们玩石头剪刀布吧
大头：好呀！我没有手，我来请机械手帮我出拳！
这一局出：{example}
客人：{text}
大头："""

MOVE_WORDS = {"石头": "ROCK", "ROCK": "ROCK", "剪刀": "SCISSORS", "SCISSORS": "SCISSORS",
              "布": "PAPER", "纸": "PAPER", "PAPER": "PAPER"}
MOVE_PATTERN = re.compile(r"石头|剪刀|布|纸|ROCK|SCISSORS|PAPER", re.IGNORECASE)
# 回答和出拳结果写在同一行时，出拳结果跟在这些说法后面
MOVE_LEAD = re.compile(r"这一局|机械手出|出的拳|出拳", re.IGNORECASE)


def run_model(prompt):
    """把提示词交给 BPU 上的模型，返回模型生成的文字（按行分开，去掉空行）。失败时抛出 RuntimeError。"""
    script = 'source ../../env.sh 4 && exec ./basic_sample --config_path "$1" --no_warmup --prompt "$2"'
    with open(LOCK_FILE, "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)   # 等前一次推理结束
        try:
            done = subprocess.run(["bash", "-c", script, "bpu_brain", CONFIG, prompt],
                                  cwd=f"{RUNTIME}/samples/basic", capture_output=True, text=True,
                                  timeout=RUN_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            raise RuntimeError("BPU 上的模型没有在限定时间内返回") from None
    output = done.stdout + done.stderr
    if done.returncode != 0 or "text_result:" not in done.stdout:
        problems = [line for line in output.splitlines() if "rror" in line or "ailed" in line]
        raise RuntimeError("BPU 上的模型没有返回结果：" + (problems[-1][:160] if problems else f"退出码 {done.returncode}"))
    lines, collecting = [], False
    for line in done.stdout.splitlines():
        if line.startswith("text_result:"):
            lines.append(line[len("text_result:"):].strip())
            collecting = True
        elif collecting:
            if not line.strip() or line.startswith("====="):
                break
            lines.append(line.strip())
    return [line for line in lines if line]


def clean_reply(text):
    """去掉回答开头可能带上的"大头："和引号。"""
    text = re.sub(r"^(大头|机器人|助理)\s*[:：]\s*", "", text.strip()).strip()
    return text.strip("“”\"' *")


def find_move(text):
    """从一段文字里找出拳。找不到时返回 None。"""
    found = MOVE_PATTERN.search(text)
    return MOVE_WORDS.get(found.group(0).upper()) if found else None


def parse_rps_answer(lines):
    """把猜拳时的生成分成 (回答, 出的拳)。回答在第一行，出拳结果在后面几行，或者和回答在同一行。"""
    reply = clean_reply(lines[0]) if lines else ""
    move = find_move(" ".join(lines[1:]))
    if move is None and len(lines) == 1:
        parts = MOVE_LEAD.split(lines[0], maxsplit=1)   # 例如"……这一局出：剪刀"
        if len(parts) == 2 and find_move(parts[1]):
            move = find_move(parts[1])
            reply = clean_reply(parts[0])   # 回答只取出拳结果前面的部分
    return reply, move


def main(argv):
    if len(argv) > 1 or (argv and argv[0] != "rps"):
        print("Usage: bpu_brain.py [rps], with the utterance on standard input", file=sys.stderr)
        return 2
    text = sys.stdin.read().strip()
    if not text:
        print("No utterance on standard input", file=sys.stderr)
        return 2

    if argv:   # 猜拳
        example = random.choice(["石头", "剪刀", "布"])
        reply, move = parse_rps_answer(run_model(RPS_PROMPT.format(example=example, text=text)))
        if reply:
            print(f"SAY {reply}")
        if move:
            print(f"MOVE {move}")
    else:
        reply = clean_reply(run_model(REPLY_PROMPT.format(text=text))[0])
        if reply:
            print(f"SAY {reply}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
