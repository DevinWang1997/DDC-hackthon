#!/usr/bin/env python3
"""Hand gestures for the DexRobot right hand on the RDK S100, rock-paper-scissors included.

The hand hangs off the ZLG USBCANFD-100U-mini on the S100 and is driven through
the vendor SDK (pyzlg_dexhand 0.1.3) that sits next to this script.

Run on the S100 (the vendor SDK is taken from /opt/dexrobot/pyzlg_dexhand-0.1.3 there,
or from the folder named by the environment variable DEXHAND_SDK):
    python3 dexhand_gesture.py query                      # read-only: print every joint angle
    python3 dexhand_gesture.py clear                      # clear latched motor errors
    python3 dexhand_gesture.py goto --joint lf_dip --deg 30   # move one joint to an absolute angle
    python3 dexhand_gesture.py flex --joint lf_dip --deg 10   # bend one joint by 10 degrees and back
    python3 dexhand_gesture.py rps                        # rock -> scissors -> paper -> open
    python3 dexhand_gesture.py rps --rounds 5 --random    # five random throws
    python3 dexhand_gesture.py pose rock                  # hold one gesture

Gestures for `pose`: rock, scissors, paper, pistol, thumbs_up, peace, middle_finger.

Keep fingers away from the palm while this runs: a folded finger can pinch.
"""
import argparse
import os
import random
import sys
import time
from pathlib import Path

# The vendor SDK is not on Python's path. Look for it in the folder named by
# DEXHAND_SDK, then where it lives on the S100, then next to this script.
SDK_DIR = Path(next((folder for folder in (
    os.environ.get("DEXHAND_SDK"),
    "/opt/dexrobot/pyzlg_dexhand-0.1.3",
    str(Path(__file__).resolve().parent),
) if folder and Path(folder).is_dir()), Path(__file__).resolve().parent))
sys.path.insert(0, str(SDK_DIR))

from pyzlg_dexhand import ControlMode, JointCommand, RightDexHand, ZCANWrapper  # noqa: E402
from pyzlg_dexhand.dexhand_protocol.messages import process_message  # noqa: E402
from pyzlg_dexhand.zcan import ZCANMessageInfo, ZCANMessageType  # noqa: E402

# ZLG USBCANFD-100U-mini, single channel, DexRobot's 1 Mbit / 5 Mbit CAN FD timing.
MINI = 43
CHANNEL = 0
RIGHT_BASE_ID = 7
FEEDBACK_BASE = 0x180
NUM_BOARDS = 6

# joint -> (board index 0-5, motor number on that board); same layout as the SDK.
# th_rot is the only joint that has never been moved on this hand.
JOINTS = {
    "th_dip": (0, 1), "th_mcp": (0, 2),
    "th_rot": (1, 1), "ff_spr": (1, 2),
    "ff_dip": (2, 1), "ff_mcp": (2, 2),
    "mf_dip": (3, 1), "mf_mcp": (3, 2),
    "rf_dip": (4, 1), "rf_mcp": (4, 2),
    "lf_dip": (5, 1), "lf_mcp": (5, 2),
}
FINGERS = ("ff", "mf", "rf", "lf")  # index, middle, ring, little

SPEED = 5000     # hardware units; the SDK default is 15000
CURRENT = 20     # SDK default; the protocol minimum is 10


class MiniCAN(ZCANWrapper):
    """Transmit flags that the 100U-mini needs on this bus (CAN FD + bit-rate switch)."""

    def send_fd_message(self, channel, id, data, flags=None):
        if flags is None:
            flags = ZCANMessageInfo()
            flags.fmt = 1
            flags.brs = 1
            flags.txm = ZCANMessageType.SINGLE
        return self.send_fd_messages(channel, [(id, data)], flags=flags) == 1


class HandError(RuntimeError):
    pass


class Hand:
    def __init__(self):
        driver = SDK_DIR / "driver" / "libusbcanfd.so"
        self.can = MiniCAN(lib_path=str(driver))
        if not self.can.open(device_type=MINI, device_index=0):
            raise HandError("could not open the ZLG adapter")
        timing = self.can._create_init_config(1_000_000, 5_000_000)
        started = (self.can.zcan.init_can(MINI, 0, CHANNEL, timing)
                   and self.can.zcan.start_can(MINI, 0, CHANNEL))
        if not started:
            self.can.close()
            raise HandError("could not start the CAN FD channel")
        self.sdk = RightDexHand(zcan=self.can, auto_init=False)

    def close(self):
        self.can.close()

    # ---- feedback -----------------------------------------------------------------
    def _request_feedback(self):
        # The frame selects no motor, so it cannot start anything, but it must
        # only go out while every joint is at rest (see `_issue`).
        return self.sdk.send_broadcast_command(
            control_mode=ControlMode.CASCADED_PID,
            enable_motors=[False] * 12,
            clear_error=False,
            request_feedback=True,
            is_right_hand=True,
        )

    def read(self, timeout=0.8):
        """Return {joint: MotorFeedback} taken from one fresh frame per board.

        Only call this while every joint is at rest.
        """
        self.can.receive_fd_messages(CHANNEL, 100, 2)  # drop stale frames
        if not self._request_feedback():
            raise HandError("feedback request was not transmitted")
        deadline = time.monotonic() + timeout
        boards = {}
        while time.monotonic() < deadline and len(boards) < NUM_BOARDS:
            for can_id, data, _ts in self.can.receive_fd_messages(CHANNEL, 100, 20):
                board = can_id - FEEDBACK_BASE - RIGHT_BASE_ID
                if 0 <= board < NUM_BOARDS and len(data) >= 48:
                    boards[board] = process_message(can_id, data).feedback
        missing = sorted(set(range(NUM_BOARDS)) - set(boards))
        if missing:
            raise HandError(f"no feedback from board(s) {missing}")
        return {name: getattr(boards[b], f"motor{m}") for name, (b, m) in JOINTS.items()}

    def _frames(self, boards, timeout=0.25):
        """Return {board: BoardFeedback} with one fresh answer from each board in `boards`."""
        deadline = time.monotonic() + timeout
        frames = {}
        while time.monotonic() < deadline and len(frames) < len(boards):
            for can_id, data, _ts in self.can.receive_fd_messages(CHANNEL, 100, 10):
                board = can_id - FEEDBACK_BASE - RIGHT_BASE_ID
                if board in boards and len(data) >= 48:
                    frames[board] = process_message(can_id, data).feedback
        return frames

    def _replies(self, boards, timeout=0.25):
        """Return {joint: MotorFeedback} from the answer each board sends to a command.

        Only boards that were just addressed answer, so this is the safe way to
        watch a joint while it moves (see `move`).
        """
        frames = self._frames(boards, timeout)
        return {name: getattr(frames[b], f"motor{m}")
                for name, (b, m) in JOINTS.items() if b in frames}

    def _watch(self, boards, timeout=0.25):
        """Like `_replies`, but also return the fingertip force of every finger seen.

        Returns ({joint: MotorFeedback}, {finger: normal force in newtons}).
        """
        frames = self._frames(boards, timeout)
        motors = {name: getattr(frames[b], f"motor{m}")
                  for name, (b, m) in JOINTS.items() if b in frames}
        forces = {self.sdk.finger_map[b]: f.touch.normal_force
                  for b, f in frames.items() if b in self.sdk.finger_map and f.touch}
        return motors, forces

    def _issue(self, commands, mode=ControlMode.CASCADED_PID):
        # One 12-byte frame per board. The 64-byte broadcast frame must not be used
        # on this hand: it does not start any motor, and a frame that selects no
        # motor (e.g. the feedback request in `read`) makes a moving motor run on
        # past its target until it hits a mechanical stop.
        return self.sdk.move_joints(
            **commands,
            control_mode=mode,
            use_broadcast=False,
            clear_error=False,
            request_feedback=True,
        )

    # ---- commands -----------------------------------------------------------------
    def clear_errors(self):
        """Send the per-board clear command and keep only boards that acknowledge it."""
        for board in range(NUM_BOARDS):
            self.sdk._clear_board_error(board)
        time.sleep(0.05)
        # A board answers with 03 a4 00 01 on CAN ID 0x80 + its board ID.
        acked = set()
        for can_id, data, _ts in self.can.receive_fd_messages(CHANNEL, 100, 200):
            if len(data) >= 4 and data[:4] == b"\x03\xa4\x00\x01":
                acked.add(can_id - 0x80 - RIGHT_BASE_ID)
        return sorted(a for a in acked if 0 <= a < NUM_BOARDS)

    def move(self, targets, settle=3.0, tol=4.0, trace=False, speed=SPEED):
        """Send position targets (degrees) and wait until every joint has arrived.

        The same per-board command is re-issued about 10 times a second; every
        re-issue is answered with fresh feedback. `tol` is 4 degrees because a
        joint stops short of its target by up to about 3 degrees when the last
        bit of a move is too small to overcome friction.

        A joint whose motor keeps reporting speed although its angle has stopped
        changing is blocked (resting on a mechanical stop or on something else).
        The move still counts as done if it is within 8 degrees of its target;
        otherwise it has failed. A motor error, a board that stops answering, or
        a move that makes no progress for a second also count as failures. On
        failure every commanded joint is told to hold where it is and HandError
        is raised. Never call `read` while a joint is moving.
        """
        def issue(angle_for):
            return self._issue({n: JointCommand(position=angle_for(n), velocity=speed, current=CURRENT)
                                for n in targets})

        def hold():
            # A board whose motor tripped its stall protection falls silent, so keep
            # the last target for joints it has stopped reporting.
            return issue(lambda n: seen[n].angle if n in seen else float(targets[n]))

        def fail(what):
            hold()
            raise HandError(f"{what}; stopped at {angles(seen)}") from None

        boards = {JOINTS[name][0] for name in targets}
        self.can.receive_fd_messages(CHANNEL, 100, 2)  # drop stale frames
        if not issue(lambda n: float(targets[n])):
            raise HandError("motion command was rejected")
        started = time.monotonic()
        last_change = {}      # joint -> (time its angle last changed, that angle)
        progress_at = started  # last time any joint moved
        missing_since = None  # first time a board did not answer
        while True:
            pose = self._replies(boards)
            seen = {n: m for n, m in pose.items() if n in targets}
            now = time.monotonic()
            if trace and seen:
                sample = "  ".join(f"{n}={m.angle:6.2f} v={m.velocity:6d} "
                                   f"i={m.current:3d} e={m.error_code}" for n, m in seen.items())
                print(f"  t={now - started:4.1f}s  {sample}", flush=True)

            errors = {n: m.error_code for n, m in seen.items() if m.error_code}
            if errors:
                fail(f"motor error on {errors}")
            if len(seen) < len(targets):
                missing_since = missing_since or now
                if now - missing_since > 0.4:
                    fail(f"no feedback from {[n for n in targets if n not in seen]}")
            else:
                missing_since = None

            blocked = set()
            for n, m in seen.items():
                changed_at, angle = last_change.get(n, (now, m.angle))
                if abs(m.angle - angle) > 0.3:       # the joint is moving
                    last_change[n] = (now, m.angle)
                    progress_at = now
                elif abs(m.velocity) <= 30:          # the joint is at rest
                    last_change[n] = (now, m.angle)
                elif now - changed_at > 0.3:         # spinning without moving
                    blocked.add(n)

            resting = {n: m for n, m in seen.items() if n not in blocked}
            others_done = all(abs(m.angle - targets[n]) <= tol for n, m in resting.items())
            if others_done and (blocked or len(seen) == len(targets)):
                if not blocked:
                    return pose
                hold()  # stop pushing against whatever blocks the joint
                if all(abs(seen[n].angle - targets[n]) <= 8 for n in blocked):
                    return pose                       # e.g. a finger on its mechanical stop
                fail(f"blocked on {sorted(blocked)}, target {targets}")
            if now - progress_at > 1.0 or now - started > settle:
                fail(f"did not reach {targets}")
            time.sleep(0.08)
            if not issue(lambda n: float(targets[n])):
                raise HandError("motion command was rejected while moving")


def angles(pose):
    return {n: round(m.angle, 2) for n, m in pose.items()}


def print_pose(pose):
    print(f"  {'joint':7s} {'angle':>7s} {'vel':>6s} {'cur':>5s} err")
    for name, m in pose.items():
        print(f"  {name:7s} {m.angle:7.2f} {m.velocity:6d} {m.current:5d} {m.error_code}")


def cmd_query(hand, _args):
    print_pose(hand.read())
    return 0


def cmd_clear(hand, _args):
    acked = hand.clear_errors()
    print(f"clear-error acknowledged by boards {acked}")
    print_pose(hand.read())
    return 0 if len(acked) == NUM_BOARDS else 1


def reset_errors(hand):
    """Clear latched motor errors so that every board answers again."""
    acked = hand.clear_errors()
    if len(acked) != NUM_BOARDS:
        raise HandError(f"only boards {acked} acknowledged the clear-error command")


def describe(pose):
    """One line with the angles a gesture reached (fingers in index, middle, ring, little order)."""
    def row(joint):
        return " ".join(f"{pose[f'{name}_{joint}'].angle:3.0f}" for name in FINGERS)

    return (f"mcp [{row('mcp')}]  dip [{row('dip')}]  "
            f"thumb {pose['th_mcp'].angle:.0f}/{pose['th_dip'].angle:.0f}  spread {pose['ff_spr'].angle:.1f}")


def cmd_goto(hand, args):
    """Move one joint to an absolute angle."""
    reset_errors(hand)
    start = hand.read()
    print(f"{args.joint} starts at {start[args.joint].angle:.2f} deg", flush=True)
    pose = hand.move({args.joint: args.deg}, settle=args.settle, trace=True, speed=args.speed)
    print(f"{args.joint} at {pose[args.joint].angle:.2f} deg (target {args.deg:.2f})", flush=True)
    return 0


def cmd_flex(hand, args):
    """Move one joint by a small angle and return it to where it started."""
    name = args.joint
    reset_errors(hand)
    start = hand.read()
    joint = start[name]
    print(f"{name} starts at {joint.angle:.2f} deg", flush=True)
    if joint.velocity:
        raise HandError(f"{name} is still moving")
    origin = round(joint.angle, 2)
    target = origin + args.deg
    try:
        pose = hand.move({name: target}, settle=args.settle, trace=True, speed=args.speed)
        print(f"{name} reached {pose[name].angle:.2f} deg (target {target:.2f})", flush=True)
    finally:
        pose = hand.move({name: origin}, settle=args.settle, trace=True, speed=args.speed)
        print(f"{name} back at {pose[name].angle:.2f} deg", flush=True)
    return 0


# ---- rock-paper-scissors ---------------------------------------------------------
EXTENDED = 1.0                      # degrees: straight, just off the mechanical stop
FIST = {"mcp": 70.0, "dip": 72.0}   # measured: every finger reaches about 71.5 / 73.6
THUMB = {  # 30 degrees short of the folded fingers; at about 35 it lands on them and stalls
    "open": {"th_mcp": EXTENDED, "th_dip": EXTENDED},
    "tucked": {"th_mcp": 30.0, "th_dip": 30.0},
}
HOLD = 1.8                          # seconds each gesture is shown

GESTURES = {  # gesture -> (folded fingers, thumb)
    "rock": (FINGERS, "tucked"),
    "scissors": (("rf", "lf"), "tucked"),
    "paper": ((), "open"),
    # Thumb and index finger extended, the other three fingers folded.
    "pistol": (("mf", "rf", "lf"), "open"),
    # Thumb extended, the four fingers folded.
    "thumbs_up": (FINGERS, "open"),
    # Middle finger extended, the other fingers and the thumb folded.
    "middle_finger": (("ff", "rf", "lf"), "tucked"),
}
# The peace sign is the same pose as scissors: the two fingers cannot be spread
# apart safely (see `targets_for`).
GESTURES["peace"] = GESTURES["scissors"]


def targets_for(folded=(), thumb="open", spread=1.0):
    """Joint targets for the whole hand.

    The thumb rotation (th_rot) is never touched. The finger spread (ff_spr)
    stays at its rest angle on purpose: spreading the fingers drags the base of
    the index finger along (3 to 11 degrees, depending on the thumb) and can
    jam against it hard enough to trip the spread motor's stall protection.
    """
    targets = {f"{finger}_{joint}": FIST[joint] if finger in folded else EXTENDED
               for finger in FINGERS for joint in ("mcp", "dip")}
    targets.update(THUMB[thumb])
    targets["ff_spr"] = spread
    return targets


def show(hand, gesture):
    """Go to one gesture, wait until every joint has arrived, and return the pose."""
    folded, thumb = GESTURES[gesture]
    reset_errors(hand)
    return hand.move(targets_for(folded, thumb), settle=6.0)


def cmd_rps(hand, args):
    if args.rounds < 1:
        raise HandError("--rounds must be at least 1")
    order = ["rock", "scissors", "paper"]
    throws = (random.choices(order, k=args.rounds) if args.random
              else [order[i % len(order)] for i in range(args.rounds)])
    print("rock-paper-scissors: " + ", ".join(throws), flush=True)
    outcome = 0
    gesture = throws[0]
    try:
        for gesture in throws:
            pose = show(hand, gesture)
            print(f"  {gesture:9s} {describe(pose)}", flush=True)
            time.sleep(HOLD)
    except HandError as error:
        print(f"ABORTED at {gesture}: {error}", file=sys.stderr, flush=True)
        outcome = 1
    finally:
        try:  # always finish with an open hand
            reset_errors(hand)
            pose = hand.move(targets_for(), settle=6.0)
            print(f"  {'open':9s} {describe(pose)}", flush=True)
        except HandError as error:
            print(f"COULD NOT OPEN THE HAND: {error}", file=sys.stderr, flush=True)
            outcome = 1
    return outcome


def cmd_pose(hand, args):
    """Go to one gesture and stay there."""
    print(f"holding {args.gesture}: {describe(show(hand, args.gesture))}", flush=True)
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("query", help="read-only pose query").set_defaults(run=cmd_query)
    sub.add_parser("clear", help="clear latched motor errors").set_defaults(run=cmd_clear)

    rps = sub.add_parser("rps", help="play: throw rock, scissors, paper (ending open)")
    rps.add_argument("--rounds", type=int, default=3, help="how many gestures to throw")
    rps.add_argument("--random", action="store_true",
                     help="throw random gestures instead of rock, scissors, paper")
    rps.set_defaults(run=cmd_rps)
    pose = sub.add_parser("pose", help="go to one gesture and stay there")
    pose.add_argument("gesture", choices=sorted(GESTURES))
    pose.set_defaults(run=cmd_pose)

    goto = sub.add_parser("goto", help="move one joint to an absolute angle")
    flex = sub.add_parser("flex", help="move one joint by a relative angle and back")
    for command, default in ((goto, 0.0), (flex, 10.0)):
        command.add_argument("--joint", required=True, choices=sorted(JOINTS))
        command.add_argument("--deg", type=float, default=default,
                             help="absolute (goto) or relative (flex) angle in degrees")
        command.add_argument("--settle", type=float, default=4.0, help="seconds to wait for arrival")
        command.add_argument("--speed", type=int, default=SPEED, help="motor speed setting")
    goto.set_defaults(run=cmd_goto)
    flex.set_defaults(run=cmd_flex)
    args = parser.parse_args()

    hand = Hand()
    try:
        return args.run(hand, args)
    except HandError as error:
        print(f"ABORTED: {error}", file=sys.stderr, flush=True)
        return 1
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr, flush=True)
        return 130
    finally:
        hand.close()


if __name__ == "__main__":
    sys.exit(main())
