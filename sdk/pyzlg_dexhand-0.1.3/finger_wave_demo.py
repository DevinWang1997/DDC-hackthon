"""Run two bounded, feedback-verified three-finger waves on the S100."""
import math
from pathlib import Path
import time

from control_right_hand import CHANNEL, MINI, MiniCAN
from pyzlg_dexhand import ControlMode, JointCommand, RightDexHand

FINGERS = {"mf_mcp": 3, "rf_mcp": 4, "lf_mcp": 5}


def read_fingers(hand):
    previous = {name: hand.board_states[board].feedback for name, board in FINGERS.items()}
    if not hand.send_broadcast_command(
        control_mode=ControlMode.CASCADED_PID,
        enable_motors=[False] * 12,
        is_right_hand=True,
        clear_error=False,
        request_feedback=True,
    ):
        raise RuntimeError("Feedback request failed")
    deadline = time.monotonic() + 1
    while time.monotonic() < deadline:
        feedback = hand.get_feedback().joints
        if all(hand.board_states[board].feedback is not previous[name] for name, board in FINGERS.items()):
            joints = {name: feedback[name] for name in FINGERS}
            for name, joint in joints.items():
                if joint.error_code != 0 or not math.isfinite(joint.angle):
                    raise RuntimeError(f"{name}: invalid angle or motor error {joint.error_code}")
            return joints
    raise RuntimeError("No fresh feedback for all three joints")


def move(hand, name, target):
    command = JointCommand(position=round(target, 2), velocity=5000, current=20)
    if not hand.move_joints(
        **{name: command},
        control_mode=ControlMode.CASCADED_PID,
        use_broadcast=False,
        clear_error=False,
    ):
        raise RuntimeError(f"{name} motion failed to submit")
    for _ in range(5):
        time.sleep(0.32)
        actual = read_fingers(hand)[name]
        if abs(actual.angle - target) <= 2.5 and not actual.velocity:
            print(f"{name}: {actual.angle:.2f} deg (target {target:.2f})", flush=True)
            return
    raise RuntimeError(f"{name} stopped at {actual.angle:.2f} deg, target {target:.2f}")


def main():
    driver = Path(__file__).resolve().parent / "driver" / "libusbcanfd.so"
    can = MiniCAN(lib_path=str(driver))
    if not can.open(device_type=MINI, device_index=0):
        raise RuntimeError("Could not open ZLG 100U-mini")
    try:
        timing = can._create_init_config(1_000_000, 5_000_000)
        if not can.zcan.init_can(MINI, 0, CHANNEL, timing) or not can.zcan.start_can(MINI, 0, CHANNEL):
            raise RuntimeError("Could not start CAN FD")
        hand = RightDexHand(zcan=can, auto_init=False)
        initial = read_fingers(hand)
        if any(joint.velocity or not -0.5 <= joint.angle <= 29 for joint in initial.values()):
            raise RuntimeError("Starting pose outside this demo's bounds")
        rest = {name: joint.angle for name, joint in initial.items()}
        curl = {name: min(angle + 12, 36) for name, angle in rest.items()}
        print(f"Initial angles: {rest}", flush=True)
        order = tuple(FINGERS)
        for number, wave in enumerate((order, order[::-1]), start=1):
            print(f"Wave {number}", flush=True)
            for name in wave:
                move(hand, name, curl[name])
            time.sleep(0.55)
            for name in wave:
                move(hand, name, rest[name])
            time.sleep(0.45)
        final = read_fingers(hand)
        if any(abs(joint.angle - rest[name]) > 2.5 for name, joint in final.items()):
            raise RuntimeError("Final pose differs from the starting pose")
        print(f"Verified two waves; final angles: { {name: joint.angle for name, joint in final.items()} }",
              flush=True)
    finally:
        can.close()


if __name__ == "__main__":
    main()
