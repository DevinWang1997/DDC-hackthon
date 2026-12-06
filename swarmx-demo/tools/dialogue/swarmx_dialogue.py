"""Run a bounded, speech-only exchange between Vbot and Unitree G1."""

import argparse
from contextlib import closing
import getpass
import json
from pathlib import Path
import re
import shlex
import sys
import time

from swarmx_rps import AUDIO_DIR, MODEL_NAME, ROBOT_IP, extract_bpu_text, read_trigger, run_bpu

G1_IP = "10.20.40.100"
TRIGGER = re.compile(r"对话|聊天|聊一聊|聊聊|打个招呼")
DEFAULT_LINES = ("你好，G1，我是大头。今天我们一起合作，好吗？",
                 "你好，大头，我是G1。当然可以，我们一起完成任务吧。")
ROS_SETUP = (
    "source /opt/vita/ros/humble/setup.bash && "
    "source /opt/vita/aorta/ros/local_setup.bash && "
    "export RMW_IMPLEMENTATION=rmw_fastrtps_cpp ROS_DOMAIN_ID=178 ROS_LOCALHOST_ONLY=1 && "
    "exec python3 -u -"
)
VBOT_TTS = """
import json
import uuid

import rclpy
from function_msgs.srv import SetSpeak

text = json.loads(encoded_text)
rclpy.init(args=[])
node = rclpy.create_node("swarmx_dialogue_speech")
try:
    client = node.create_client(SetSpeak, "/speech/set_speak")
    if not client.wait_for_service(timeout_sec=5):
        raise RuntimeError("Vbot TTS service not found")
    request = SetSpeak.Request()
    request.target_state = 1
    request.mode = SetSpeak.Request.HUMAN_VOICE
    request.req_id = uuid.uuid4().hex
    request.pre_check = text is None
    request.human_language_text = text if text is not None else "语音服务检查"
    response = client.call_async(request)
    rclpy.spin_until_future_complete(node, response, timeout_sec=8)
    if not response.done():
        raise RuntimeError("Vbot TTS request timed out")
    reply = response.result()
    if not reply.success or reply.error_code != 0:
        raise RuntimeError(f"Vbot TTS rejected ({reply.error_code}): {reply.message}")
    print("SWARMX_TTS_OK", flush=True)
finally:
    node.destroy_node()
    rclpy.shutdown()
"""


def make_lines(topic, use_model):
    if not use_model:
        return DEFAULT_LINES
    prompt = ("/no_think\n根据用户的请求，写大头和G1之间的两行中文对话。"
              "让大头直接称呼G1并提问，让G1直接称呼大头并回答同一个问题。"
              "每句不超过35个字，不要复述用户的请求，也不要给出动作指令。"
              "\n示例请求：互相问好。\n"
              "VBOT: G1，你好！今天过得怎么样？\nG1: 大头，你好！我今天很好。\n"
              "现在只输出两行，仍分别以 VBOT: 和 G1: 开头。\n用户请求："
              + json.dumps(topic[:100], ensure_ascii=False))
    reply = extract_bpu_text(run_bpu(prompt))
    matched = re.fullmatch(r"VBOT\s*[:：]\s*([^\n]+)\n\s*G1\s*[:：]\s*([^\n]+)", reply)
    if not matched or any(not 1 <= len(line.strip()) <= 65 or line.strip() == topic.strip()
                          for line in matched.groups()):
        raise RuntimeError(f"{MODEL_NAME} did not return two short marked dialogue lines")
    return tuple(line.strip() for line in matched.groups())


def connect_vbot(args, password):
    import paramiko

    client = paramiko.SSHClient()
    client.load_system_host_keys()
    if args.known_hosts.is_file():
        client.load_host_keys(str(args.known_hosts))
    try:
        client.connect(ROBOT_IP, username="vbot", password=password, timeout=6,
                       banner_timeout=6, auth_timeout=6)
    except Exception:
        client.close()
        raise
    return client


def vbot_speech(client, text):
    # The text is passed as data on stdin. The fixed command executes only the TTS adapter.
    command = "bash -lc " + shlex.quote(ROS_SETUP)
    transport = client.get_transport()
    with transport.open_session(timeout=6) as session:
        session.set_combine_stderr(True)
        session.settimeout(16)
        session.exec_command(command)
        payload = "encoded_text = " + repr(json.dumps(text)) + "\n"
        session.sendall((payload + VBOT_TTS).encode("utf-8"))
        session.shutdown_write()
        output = session.makefile("r").read()
        if session.recv_exit_status() != 0 or "SWARMX_TTS_OK" not in output.splitlines():
            raise RuntimeError(f"Vbot speech failed: {output.strip()[-350:]}")


def connect_g1(interface, domain, use_peer):
    from unitree_sdk2py.core import channel
    from unitree_sdk2py.g1.audio.g1_audio_client import AudioClient

    if use_peer:
        channel.ChannelConfigHasInterface = channel.ChannelConfigHasInterface.replace(
            "</General>", "<AllowMulticast>false</AllowMulticast></General>"
            f'<Discovery><Peers><Peer Address="{G1_IP}"/></Peers></Discovery>'
        )
    channel.ChannelFactoryInitialize(domain, interface)
    client = AudioClient()
    client.SetTimeout(4.0)
    client.Init()
    code, volume = client.GetVolume()
    if code != 0:
        raise RuntimeError(f"G1 voice GetVolume failed (Unitree SDK code {code})")
    return client, volume


def play_exchange(lines, vbot, g1, gap, sleep=time.sleep):
    first, second = lines
    vbot_speech(vbot, first)
    print(json.dumps({"speaker": "Vbot", "tts": "accepted", "text": first}, ensure_ascii=False), flush=True)
    sleep(gap)
    code = g1.TtsMaker(second, 0)
    if code != 0:
        raise RuntimeError(f"G1 TTS rejected the reply (Unitree SDK code {code})")
    print(json.dumps({"speaker": "G1", "tts": "accepted", "text": second}, ensure_ascii=False), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("preview", "probe-g1", "probe-vbot", "speak"))
    parser.add_argument("--interface", default="wlan0")
    parser.add_argument("--domain", type=int, default=0)
    parser.add_argument("--g1-peer", action="store_true", help="Use direct DDS discovery with the G1 IP")
    parser.add_argument("--known-hosts", type=Path, default=Path("/opt/swarmx/vbot-asr/vbot_known_hosts"))
    parser.add_argument("--ask-vbot-password", action="store_true", help="Prompt for the Vbot SSH password")
    parser.add_argument("--topic", default="Vbot 邀请 G1 合作完成任务")
    parser.add_argument("--model", action="store_true", help="Generate two lines on the S100 BPU")
    parser.add_argument("--wait-asr", action="store_true", help="Wait for a new Vbot dialogue request")
    parser.add_argument("--audio-dir", type=Path, default=AUDIO_DIR)
    parser.add_argument("--gap", type=float, default=6, help="Seconds to allow for Vbot speech before G1 answers")
    args = parser.parse_args()
    if not 0 <= args.domain <= 232 or not 1 <= args.gap <= 30:
        parser.error("Use DDS domain 0–232 and speech gap 1–30 seconds")
    if args.wait_asr and (args.mode not in ("preview", "speak") or not args.model):
        parser.error("--wait-asr requires preview or speak with --model")
    try:
        if args.mode in ("probe-g1", "speak"):
            g1, volume = connect_g1(args.interface, args.domain, args.g1_peer)
            print(json.dumps({"g1_voice": "available", "volume": volume}), flush=True)
        if args.mode in ("probe-vbot", "speak"):
            password = getpass.getpass("Vbot SSH password: ") if args.ask_vbot_password else None
            with closing(connect_vbot(args, password)) as vbot:
                vbot_speech(vbot, None)
                print(json.dumps({"vbot_tts": "precheck_accepted"}), flush=True)
                if args.mode == "speak":
                    play_exchange(dialogue_lines(args), vbot, g1, args.gap)
        elif args.mode == "preview":
            lines = dialogue_lines(args)
            for speaker, line in zip(("Vbot", "G1"), lines):
                print(json.dumps({"speaker": speaker, "text": line, "preview": True}, ensure_ascii=False))
    except Exception as error:
        parser.exit(1, f"{error}\n")


def dialogue_lines(args):
    topic = args.topic
    if args.wait_asr:
        event = read_trigger(
            args.audio_dir / "asr.jsonl", 60, TRIGGER,
            ready_message="READY: 请对 Vbot 说「大头，跟 G1 聊天」",
        )
        topic = event["text"]
    return make_lines(topic, args.model)


if __name__ == "__main__":
    main()
