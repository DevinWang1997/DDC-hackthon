"""Hardware adapters for the official VBOT Lab recipe and Unitree SDK2."""
import json
import shlex
import socket
import subprocess


class DeviceError(RuntimeError):
    """A device did not supply the required data or accept the request."""


STATUS_FIELDS = ("heartbeat_seq", "posture", "motion", "current_action", "stamp_ns")


def parse_vbot_samples(output):
    samples = []
    for line in output.splitlines():
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(item, dict) and all(field in item for field in STATUS_FIELDS):
            sample = {field: item[field] for field in STATUS_FIELDS}
            if type(sample["stamp_ns"]) is not int or sample["stamp_ns"] <= 0:
                raise DeviceError("Vbot returned an invalid locomotion timestamp")
            if any(type(sample[field]) is not int for field in ("heartbeat_seq", "posture", "motion")):
                raise DeviceError("Vbot returned invalid locomotion fields")
            samples.append(sample)
    if len(samples) != 3:
        raise DeviceError(f"Vbot returned {len(samples)} complete samples; expected 3")
    if any(
        first["stamp_ns"] >= second["stamp_ns"] or first["heartbeat_seq"] == second["heartbeat_seq"]
        for first, second in zip(samples, samples[1:])
    ):
        raise DeviceError("Vbot telemetry did not advance across three frames")
    return samples[-1]


class Vbot:
    def __init__(self, target, recipe_dir, timeout):
        self.target = target
        self.recipe_dir = recipe_dir
        self.timeout = timeout

    def observation(self):
        command = (
            f"cd {shlex.quote(self.recipe_dir)} && "
            "env -u PYTHONPATH -u AORTA_CORE_FFI_LIB PYTHONNOUSERSITE=1 "
            'PATH="/opt/vita/aorta/bin:$PATH" '
            "ZENOH_SESSION_CONFIG_URI=/opt/vita/aorta/edu/edu_session.json5 "
            ".venv/bin/python -m recipes.subscribe-state.main "
            f"--execute --count 3 --timeout {self.timeout}"
        )
        try:
            reply = subprocess.run(
                ["ssh", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
                 "-o", f"ConnectTimeout={self.timeout}", "-o", "ConnectionAttempts=1",
                 "--", self.target, command],
                capture_output=True, text=True, check=False, timeout=2 * self.timeout + 2,
            )
        except subprocess.TimeoutExpired as error:
            raise DeviceError("Vbot SSH or telemetry timed out") from error
        except OSError as error:
            raise DeviceError(f"Could not start SSH: {error}") from error
        if reply.returncode:
            message = reply.stderr.strip() or reply.stdout.strip()
            raise DeviceError(f"Vbot recipe failed ({reply.returncode}): {message[-600:]}")
        return parse_vbot_samples(reply.stdout)


class G1:
    def __init__(self, interface, domain, timeout):
        try:
            socket.if_nametoindex(interface)
        except OSError as error:
            raise DeviceError(f"Local G1 interface does not exist: {interface}") from error
        try:
            from unitree_sdk2py.core.channel import ChannelFactoryInitialize
            from unitree_sdk2py.g1.loco.g1_loco_client import LocoClient
        except ImportError as error:
            raise DeviceError(f"Unitree SDK2 Python is unavailable: {error}") from error
        ChannelFactoryInitialize(domain, interface)
        self.client = LocoClient()
        self.client.SetTimeout(float(timeout))
        self.client.Init()

    def fsm(self):
        code, value = self.client.GetFsmId()
        if code != 0 or type(value) is not int:
            raise DeviceError(f"G1 did not return a valid FSM ID (SDK code {code})")
        return value

    def acknowledge(self):
        # WaveHand(False) wraps SetTaskId(0) but drops its return value.
        code = self.client.SetTaskId(0)
        if code != 0:
            raise DeviceError(f"G1 wave acknowledgement not accepted (SDK code {code})")
        return code


class SimulatedVbot:
    def observation(self):
        return parse_vbot_samples("\n".join(json.dumps({
            "heartbeat_seq": seq,
            "posture": 1,
            "motion": 0,
            "current_action": "",
            "stamp_ns": 1000 + seq,
        }) for seq in range(1, 4)))


class SimulatedG1:
    def fsm(self):
        return 500

    def acknowledge(self):
        return 0


def vbot_idle(observation):
    return observation["posture"] in (1, 2) and observation["motion"] == 0
