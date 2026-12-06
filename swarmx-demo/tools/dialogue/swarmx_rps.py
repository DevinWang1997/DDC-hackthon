"""Play one voice-triggered game of rock-paper-scissors on the S100."""

import argparse
import fcntl
import json
import math
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import time


ROBOT_IP = "10.20.40.42"
AUDIO_DIR = Path("/userdata/rdkstudio/projects/swarmx-demo/audio_text")
BPU_RUNTIME = Path("/opt/swarmx/rps-bpu/oellm_runtime_s100")
BPU_CONFIG = BPU_RUNTIME / "configs/Qwen3_config/qwen3_0.6b_w8_config.json"
MODEL_NAME = "Qwen3-0.6B-w8"
SDK_DIR = Path("/opt/dexrobot/pyzlg_dexhand-0.1.3")
LABELS = {"ROCK": "石头", "PAPER": "布", "SCISSORS": "剪刀"}
GAME_TRIGGER = re.compile(r"猜拳|剪刀石头布|石头剪刀布")


def read_trigger(path, wait, trigger=GAME_TRIGGER, *, ready_message=None):
    with path.open("rb") as source:
        source.seek(0, os.SEEK_END)
        print(ready_message or "READY: waiting for a new Vbot rock-paper-scissors transcript", flush=True)
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            position = source.tell()
            line = source.readline()
            if not line.endswith(b"\n"):
                if path.stat().st_size < position:
                    raise RuntimeError("ASR history was cleared while waiting for a new round")
                source.seek(position)
                time.sleep(0.1)
                continue
            try:
                event = json.loads(line)
            except (ValueError, UnicodeError):
                continue
            text = event.get("text")
            if (event.get("type") == "asr" and event.get("robot") == ROBOT_IP
                    and isinstance(text, str) and trigger.search(text)):
                return event
    raise RuntimeError("No matching new Vbot transcript before the deadline")


def parse_model_reply(output):
    move = output.strip()
    if move not in LABELS:
        raise RuntimeError(f"{MODEL_NAME} did not return exactly one allowed move")
    return move


def extract_bpu_text(output):
    match = re.search(r"(?m)^text_result:[ \t]*(.*?)(?=^=====|\Z)", output, re.S)
    if match is None:
        raise RuntimeError("OELLM did not return a text_result")
    return re.sub(r"\A\s*<think>.*?</think>\s*", "", match[1], flags=re.S).strip()


def read_bpu_reply(output):
    return parse_model_reply(extract_bpu_text(output))


def run_bpu(prompt):
    config = json.loads(BPU_CONFIG.read_text(encoding="utf-8"))
    backends = config.get("backends", {})
    if (config.get("soc") != "s100" or config.get("runtime_type") != "LLM"
            or Path(config.get("lm_model_file", "")).suffix != ".hbm"
            or backends.get("prefill") != [1] or backends.get("decode") != [1]):
        raise RuntimeError("The model profile must target the S100 BPU for prefill and decode")
    sample = BPU_RUNTIME / "samples/basic"
    libraries = [str(BPU_RUNTIME / "lib"), os.environ.get("LD_LIBRARY_PATH", "")]
    env = {**os.environ, "LD_LIBRARY_PATH": ":".join(filter(None, libraries)),
           "HB_DNN_USER_DEFINED_L2M_SIZES": "6:6:6:6"}
    result = subprocess.run(
        [str(sample / "basic_sample"), "--config_path", str(BPU_CONFIG), "--prompt", prompt,
         "--mode", "sync", "--no_warmup", "--sampler_config_path", str(sample / "sampler_config.json")],
        cwd=sample, env=env, capture_output=True, text=True, timeout=100, check=False,
    )
    if result.returncode:
        detail = next((line.strip() for line in reversed(result.stderr.splitlines()) if line.strip()), "")
        raise RuntimeError(f"{MODEL_NAME} exited with {result.returncode}: {detail}")
    return result.stdout


def choose_move():
    order = list(LABELS)
    secrets.SystemRandom().shuffle(order)
    prompt = ("/no_think\nWe are playing rock-paper-scissors. The choices already shuffled are "
              f"{', '.join(order)}. Choose the first option. Output exactly that uppercase word.")
    move = read_bpu_reply(run_bpu(prompt))
    if move != order[0]:
        raise RuntimeError(f"{MODEL_NAME} did not follow the randomized draw")
    return move


def show_hand(move):
    sys.path.insert(0, str(SDK_DIR))
    from dexhand_gesture import GESTURES, Hand, targets_for

    folded, thumb = GESTURES[move.lower()]
    targets = targets_for(folded, thumb)
    targets.pop("ff_spr")
    hand = Hand()
    try:
        initial = hand.read()
        invalid = [name for name, feedback in initial.items()
                   if feedback.error_code != 0 or abs(feedback.velocity) > 20
                   or not math.isfinite(feedback.angle)]
        if invalid:
            raise RuntimeError(f"Hand motion blocked by invalid feedback on {', '.join(invalid)}")
        changes = {name: angle for name, angle in targets.items()
                   if abs(initial[name].angle - angle) > 4.0}
        measured = {**initial, **hand.move(changes, settle=6.0)} if changes else initial
        unverified = [name for name, target in targets.items()
                      if measured[name].error_code != 0 or abs(measured[name].angle - target) > 4.0]
        if unverified:
            raise RuntimeError(f"Gesture could not be verified on {', '.join(unverified)}")
        return {name: round(measured[name].angle, 2) for name in targets}, bool(changes)
    finally:
        hand.close()


def write_result(directory, result):
    temporary = directory / ".rps_latest.json.tmp"
    payload = json.dumps(result, ensure_ascii=False, indent=2)
    temporary.write_text(payload + "\n", encoding="utf-8")
    temporary.replace(directory / "rps_latest.json")
    print(payload, flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--audio-dir", type=Path, default=AUDIO_DIR)
    parser.add_argument("--wait", type=float, default=75)
    parser.add_argument("--actuate", action="store_true", help="Show one verified hand gesture")
    args = parser.parse_args()
    try:
        with (args.audio_dir / ".rps.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            event = read_trigger(args.audio_dir / "asr.jsonl", args.wait)
            print(f"Received the new Vbot transcript; running {MODEL_NAME} on S100 BPU", flush=True)
            move = choose_move()
            result = {"source": event, "model": MODEL_NAME, "backend": "S100 BPU", "move": move,
                      "text": LABELS[move], "hand": "pending" if args.actuate else "preview"}
            write_result(args.audio_dir, result)
            if args.actuate:
                try:
                    result["joint_degrees"], moved = show_hand(move)
                except (OSError, RuntimeError) as error:
                    result.update(hand="failed", error=str(error))
                    write_result(args.audio_dir, result)
                    raise
                result["hand"] = "verified" if moved else "already_in_pose"
                write_result(args.audio_dir, result)
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
