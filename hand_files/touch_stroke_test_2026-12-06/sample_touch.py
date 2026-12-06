#!/usr/bin/env python3
"""Read-only sampler for the fingertip touch sensors of the DexRobot right hand.

Runs on the S100 and takes the vendor SDK from /opt/dexrobot/pyzlg_dexhand-0.1.3.
It sends nothing but feedback requests (frames that select no motor), so no joint
is commanded. Every joint must be at rest while it runs. Each feedback frame is
written to standard output as one JSON line; lines that start with "{" are data.

    cd /opt/dexrobot/pyzlg_dexhand-0.1.3
    python3 -u - 120 < sample_touch.py > raw.jsonl      # sample for 120 seconds
"""
import json
import sys
import time

sys.path.insert(0, "/opt/dexrobot/pyzlg_dexhand-0.1.3")

from dexhand_gesture import (CHANNEL, FEEDBACK_BASE, NUM_BOARDS,  # noqa: E402
                             RIGHT_BASE_ID, Hand, HandError)

PERIOD = 0.05        # seconds between two feedback requests
ANSWER_TIME = 0.04   # seconds a board is given to answer one request


def emit(record):
    print(json.dumps(record), flush=True)


def main(seconds):
    try:
        hand = Hand()
    except HandError as error:
        emit({"event": "abort", "reason": str(error)})
        return 2
    try:
        hand.can.receive_fd_messages(CHANNEL, 100, 2)            # drop stale frames
        idle = hand.can.receive_fd_messages(CHANNEL, 100, 300)   # listen 0.3 s, send nothing
        if idle:
            emit({"event": "abort", "reason": "CAN traffic although no controller runs",
                  "frames": len(idle)})
            return 3
        emit({"event": "start", "seconds": seconds})
        started = time.monotonic()
        requests = failed = 0
        while True:
            elapsed = time.monotonic() - started
            if elapsed >= seconds:
                break
            hand.can.receive_fd_messages(CHANNEL, 100, 1)
            if not hand._request_feedback():
                failed += 1
                emit({"event": "send_failed", "t": round(elapsed, 4)})
                time.sleep(PERIOD)
                continue
            requests += 1
            frames = set()
            deadline = time.monotonic() + ANSWER_TIME
            while time.monotonic() < deadline and len(frames) < NUM_BOARDS:
                for can_id, data, _ts in hand.can.receive_fd_messages(CHANNEL, 100, 5):
                    board = can_id - FEEDBACK_BASE - RIGHT_BASE_ID
                    if 0 <= board < NUM_BOARDS and board not in frames:
                        frames.add(board)
                        emit({"t": round(time.monotonic() - started, 4),
                              "board": RIGHT_BASE_ID + board, "id": can_id,
                              "len": len(data), "raw": data.hex()})
            if len(frames) < NUM_BOARDS:
                emit({"event": "missing", "t": round(elapsed, 4),
                      "boards": sorted(RIGHT_BASE_ID + b for b in frames)})
            time.sleep(PERIOD)
        emit({"event": "end", "requests": requests, "failed": failed,
              "seconds": round(time.monotonic() - started, 2)})
        return 0
    finally:
        hand.close()


if __name__ == "__main__":
    sys.exit(main(float(sys.argv[1]) if len(sys.argv) > 1 else 60.0))
