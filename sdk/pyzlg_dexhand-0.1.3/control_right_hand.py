"""S100 smoke test using the DexRobot Python SDK and ZLG 100U-mini."""
import argparse
import math
from pathlib import Path
import time

from pyzlg_dexhand import ControlMode, JointCommand, RightDexHand, ZCANWrapper

from pyzlg_dexhand.zcan import ZCANMessageInfo, ZCANMessageType

MINI = 43
CHANNEL = 0
MIDDLE_BOARD = 3
MIDDLE_JOINT = "mf_mcp"


class MiniCAN(ZCANWrapper):
    """Use the 100U-mini transmit flags verified on this CAN FD bus."""

    def send_fd_message(self, channel, id, data, flags=None):
        if flags is None:
            flags = ZCANMessageInfo()
            flags.fmt = 1
            flags.brs = 1
            flags.txm = ZCANMessageType.SINGLE
        return self.send_fd_messages(channel, [(id, data)], flags=flags) == 1


def read_middle(hand):
    previous = hand.board_states[MIDDLE_BOARD].feedback
    sent = hand.send_broadcast_command(
        control_mode=ControlMode.CASCADED_PID,
        enable_motors=[False] * 12,
        clear_error=False,
        request_feedback=True,
        is_right_hand=True,
    )
    if not sent:
        raise RuntimeError("Could not request feedback")
    timeout = time.monotonic() + 1
    while time.monotonic() < timeout:
        joint = hand.get_feedback().joints[MIDDLE_JOINT]
        if (
            hand.board_states[MIDDLE_BOARD].feedback is not previous
            and math.isfinite(joint.angle)
            and joint.error_code is not None
        ):
            return joint
    raise RuntimeError("No complete middle-finger feedback")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--move-once", action="store_true", help="Bend the middle MCP by 12 degrees")
    args = parser.parse_args()
    driver = Path(__file__).resolve().parent / "driver" / "libusbcanfd.so"
    can = MiniCAN(lib_path=str(driver))
    if not can.open(device_type=MINI, device_index=0):
        raise RuntimeError("Could not open the ZLG 100U-mini")
    try:
        # Use the SDK's 1/5 Mbps timings and the same channel setup verified on this S100.
        timing = can._create_init_config(1_000_000, 5_000_000)
        if not can.zcan.init_can(MINI, 0, CHANNEL, timing) or not can.zcan.start_can(MINI, 0, CHANNEL):
            raise RuntimeError("Could not start CAN FD channel")
        hand = RightDexHand(zcan=can, auto_init=False)
        firmware = hand.get_board_firmware_version(MIDDLE_BOARD)
        if firmware is None:
            raise RuntimeError("Middle-finger controller did not answer the SDK")
        print(f"Firmware {firmware:#06x}", flush=True)
        before = read_middle(hand)
        print(f"Before: {before.angle:.2f} deg; velocity={before.velocity}; error={before.error_code:#04x}", flush=True)
        if not args.move_once:
            return
        if before.error_code or before.velocity or not -0.5 <= before.angle <= 22:
            raise RuntimeError("Middle-finger starting state is outside the test bounds")
        target = before.angle + 12
        command = JointCommand(position=round(target, 2), velocity=5000, current=20)
        if not hand.move_joints(
            mf_mcp=command,
            control_mode=ControlMode.CASCADED_PID,
            use_broadcast=False,
            clear_error=False,
        ):
            raise RuntimeError("The SDK could not submit the movement")
        print(f"SDK target: {target:.2f} deg", flush=True)
        for _ in range(5):
            time.sleep(0.3)
            after = read_middle(hand)
            print(f"After: {after.angle:.2f} deg; error={after.error_code:#04x}", flush=True)
            if after.error_code:
                raise RuntimeError("Middle-finger controller reported an error")
            if abs(after.angle - target) <= 2 and after.velocity == 0:
                print(f"Verified displacement: {after.angle - before.angle:+.2f} deg", flush=True)
                return
        raise RuntimeError("Target position was not verified")
    finally:
        can.close()


if __name__ == "__main__":
    main()
