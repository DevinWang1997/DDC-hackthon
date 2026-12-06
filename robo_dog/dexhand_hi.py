#!/usr/bin/env python3
"""让灵巧手举着张开的手打招呼。

默认是举起张开的手并保持不动。灵巧手没有手腕，不能摇整只手；如果想摆动，
只能让四根手指一起轻轻屈伸（加 --wave），但这样偶尔会触发手指的堵转保护，
所以默认不摆动。结束时手是张开的。

在 S100 上运行，和 dexhand_gesture.py 放在同一个目录：
    python3 dexhand_hi.py               # 举着张开的手 8 秒
    python3 dexhand_hi.py --seconds 20  # 持续 20 秒
    python3 dexhand_hi.py --wave        # 举着张开的手，同时让手指摆动（偶尔会触发保护）

运行时不要让手指碰到灵巧手。
"""
import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from dexhand_gesture import FINGERS, Hand, HandError, describe, reset_errors, targets_for  # noqa: E402

WAVE_BEND = 20.0   # 四指根部关节每次弯到的角度
WAVE_REST = 8.0    # 回落到的角度。不完全伸直：接近伸直的位置摩擦大，手指容易停在中途
SETTLE = 3.0       # 每次摆动最多等多久（秒）


def wave(hand, seconds, still):
    """举着张开的手 seconds 秒。still 为假时让手指摆动。结束时手是张开的。"""
    reset_errors(hand)
    pose = hand.move(targets_for(), settle=6.0)
    print(f"open  {describe(pose)}", flush=True)
    try:
        if still:
            time.sleep(seconds)
        else:
            deadline = time.monotonic() + seconds
            bent = False
            while time.monotonic() < deadline:
                targets = targets_for()
                for finger in FINGERS:
                    targets[f"{finger}_mcp"] = WAVE_BEND if not bent else WAVE_REST
                try:
                    hand.move(targets, settle=SETTLE)
                except HandError as error:  # 摆动途中没到位不算失败：停下来，最后把手张开就行
                    print(f"wave stopped early: {error}", file=sys.stderr, flush=True)
                    break
                bent = not bent
                time.sleep(0.1)
    finally:
        try:  # 无论中途发生什么，最后都让手回到张开的状态
            reset_errors(hand)
            pose = hand.move(targets_for(), settle=6.0)
            print(f"open  {describe(pose)}", flush=True)
        except HandError as error:
            print(f"COULD NOT OPEN THE HAND: {error}", file=sys.stderr, flush=True)
            return 1
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--seconds", type=float, default=8.0, help="how long to keep greeting (default 8)")
    parser.add_argument("--wave", action="store_true",
                        help="also wave the fingers (this sometimes trips the hand's stall protection)")
    args = parser.parse_args()

    hand = Hand()
    try:
        return wave(hand, args.seconds, still=not args.wave)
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
