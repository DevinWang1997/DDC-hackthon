#!/usr/bin/env python3
"""Show a fixed series of gestures with the DexRobot right hand, each held for a few seconds.

The series is the demo script: a thumbs-up, then a game of rock-paper-scissors
that ends with a pistol and a middle finger (see SERIES below).

Run on the S100, next to dexhand_gesture.py, which this script takes the hand
control from:
    python3 dexhand_gesture_series.py            # the series, 5 seconds per gesture
    python3 dexhand_gesture_series.py --hold 3   # 3 seconds per gesture

The hand opens when the series is over, and also when it is interrupted or a
gesture fails. Keep fingers away from the palm while this runs: a folded finger
can pinch.
"""
import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from dexhand_gesture import GESTURES, Hand, HandError, describe, show  # noqa: E402

SERIES = [  # the gestures in order; each comment is the line of the script it answers
    "thumbs_up",      # shown first, before the game starts
    "paper",          # 机器手你只能出布 -> 机器人出布
    "scissors",       # 你出布，我也出布，我让你赢 -> 机器人出剪刀
    "rock",           # 你出布，我要出剪刀 -> 机器人出石头
    "pistol",         # 我出剪刀，你出布 -> 机器人出枪
    "middle_finger",  # 机器人出中指
]
HOLD = 5.0     # seconds each gesture is shown


def play(hand, series, hold):
    """Show every gesture of `series` for `hold` seconds, then open the hand."""
    print("gesture series: " + ", ".join(series), flush=True)
    outcome = 0
    gesture = series[0]
    try:
        for gesture in series:
            pose = show(hand, gesture)
            print(f"  {gesture:13s} {describe(pose)}", flush=True)
            time.sleep(hold)
    except HandError as error:
        print(f"ABORTED at {gesture}: {error}", file=sys.stderr, flush=True)
        outcome = 1
    finally:
        try:  # always finish with an open hand
            pose = show(hand, "paper")
            print(f"  {'open':13s} {describe(pose)}", flush=True)
        except HandError as error:
            print(f"COULD NOT OPEN THE HAND: {error}", file=sys.stderr, flush=True)
            outcome = 1
    return outcome


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--hold", type=float, default=HOLD, help="seconds to show each gesture")
    args = parser.parse_args()
    if args.hold < 0:
        parser.error("--hold cannot be negative")
    unknown = [name for name in SERIES if name not in GESTURES]
    if unknown:   # SERIES is edited by hand: catch a misspelt gesture before the hand moves
        parser.error(f"unknown gesture(s) {unknown}; choose from {sorted(GESTURES)}")

    hand = Hand()
    try:
        return play(hand, SERIES, args.hold)
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr, flush=True)
        return 130
    finally:
        hand.close()


if __name__ == "__main__":
    sys.exit(main())
