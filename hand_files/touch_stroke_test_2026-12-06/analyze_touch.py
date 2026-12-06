#!/usr/bin/env python3
"""Decode and summarise raw.jsonl, the log written by sample_touch.py.

Standard library only. Run it next to the log:

    python3 -I analyze_touch.py raw.jsonl

It prints a summary and writes tables next to the log:
    touch_samples.csv      one row per sample and fingertip (the seven touch values), all five fingertips
    finger_<name>.csv      the same rows, one file per fingertip: th, ff, mf, rf, lf
    joint_samples.csv      one row per sample and joint (angle, velocity, current, error code)
An empty direction means 65535 in the frame, i.e. no valid direction because nothing touches.
"""
import csv
import json
import math
import statistics
import struct
import sys
from collections import Counter, defaultdict

FINGER = {7: "th", 9: "ff", 10: "mf", 11: "rf", 12: "lf"}
FINGER_CN = {"th": "拇指", "ff": "食指", "mf": "中指", "rf": "无名指", "lf": "小指"}
JOINTS = {  # joint -> (board id, motor number on the board)
    "th_dip": (7, 1), "th_mcp": (7, 2), "th_rot": (8, 1), "ff_spr": (8, 2),
    "ff_dip": (9, 1), "ff_mcp": (9, 2), "mf_dip": (10, 1), "mf_mcp": (10, 2),
    "rf_dip": (11, 1), "rf_mcp": (11, 2), "lf_dip": (12, 1), "lf_mcp": (12, 2),
}
FINGERS = ("th", "ff", "mf", "rf", "lf")
FORCE_ON = 0.02   # newtons: above this a fingertip counts as touching
GAP = 0.3         # seconds: a pause this long ends a contact segment
INVALID_DIR = 65535


def load(path):
    """Group the frames of the log into samples: one sample is the answer to one request."""
    samples, events, current, last_t = [], [], [], None
    with open(path) as handle:
        for line in handle:
            if not line.startswith("{"):
                continue
            record = json.loads(line)
            if "raw" not in record:
                events.append(record)
                continue
            if last_t is not None and record["t"] - last_t > 0.03:
                samples.append(current)
                current = []
            current.append((record["t"], record["board"], bytes.fromhex(record["raw"])))
            last_t = record["t"]
    if current:
        samples.append(current)
    return samples, events


def touch(frame):
    return {
        "nf": struct.unpack("<f", frame[16:20])[0],                 # normal force, N
        "nfd": int.from_bytes(frame[20:24], "little"),              # normal force delta, raw
        "tf": struct.unpack("<f", frame[24:28])[0],                 # tangential force, N
        "tfd": int.from_bytes(frame[28:32], "little"),              # tangential force delta, raw
        "dir": int.from_bytes(frame[32:34], "little"),              # direction, degrees
        "prox": int.from_bytes(frame[34:38], "little"),             # proximity, raw
        "temp": int.from_bytes(frame[38:42], "little"),             # temperature, Celsius
    }


def motor(frame, number):
    o = 0 if number == 1 else 6
    a = 12 if number == 1 else 14
    e = 42 if number == 1 else 44
    return {
        "angle": int.from_bytes(frame[a:a + 2], "little", signed=True) / 100.0,
        "velocity": int.from_bytes(frame[o + 2:o + 4], "little", signed=True),
        "current": int.from_bytes(frame[o:o + 2], "little", signed=True),
        "enc_pos": int.from_bytes(frame[o + 4:o + 6], "little", signed=True),
        "enc_raw": int.from_bytes(frame[e:e + 2], "little"),
        "error": frame[46 if number == 1 else 47],
        "impedance": struct.unpack("<f", frame[48 if number == 1 else 52:52 if number == 1 else 56])[0],
    }


def touching(values):
    return values["nf"] > FORCE_ON or abs(values["tf"]) > FORCE_ON


def segments(series):
    """Split a fingertip's samples into contact segments."""
    found, start, block = [], None, []
    for t, values in series:
        if touching(values):
            if start is not None and t - block[-1][0] > GAP:
                found.append(block)
                start = None
            if start is None:
                start, block = t, []
            block.append((t, values))
    if block:
        found.append(block)
    return found


def circular_mean(degrees):
    if not degrees:
        return None, 0.0
    x = sum(math.cos(math.radians(d)) for d in degrees)
    y = sum(math.sin(math.radians(d)) for d in degrees)
    return math.degrees(math.atan2(y, x)) % 360, math.hypot(x, y) / len(degrees)


def median(values):
    return statistics.median(values) if values else float("nan")


def main(path):
    samples, events = load(path)
    series = defaultdict(list)       # finger -> [(t, touch values)]
    joints = defaultdict(list)       # joint -> [(t, motor values)]
    for sample in samples:
        t = sum(item[0] for item in sample) / len(sample)
        for _t, board, frame in sample:
            if board in FINGER:
                series[FINGER[board]].append((t, touch(frame)))
    for joint, (board, number) in JOINTS.items():
        for sample in samples:
            for _t, b, frame in sample:
                if b == board:
                    joints[joint].append((sum(item[0] for item in sample) / len(sample), motor(frame, number)))
                    break

    first = min(t for s in series.values() for t, _ in s)
    last = max(t for s in series.values() for t, _ in s)
    print("=== 1. the recording ===")
    print(f"samples (one per feedback request): {len(samples)}")
    print(f"duration: {last - first:.1f} s, about {len(samples) / (last - first):.1f} samples per second")
    for event in events:
        print(f"event: {event}")

    print("\n=== 2. fingertip contact, per finger ===")
    print(f"{'finger':8s} {'seg':>3s} {'start_s':>8s} {'end_s':>8s} {'dur_s':>6s} {'n':>4s} "
          f"{'maxN':>6s} {'meanN':>6s} {'maxT':>6s} {'dir_n':>5s} {'dir_mean':>8s} {'dir_R':>5s} {'dir_min':>7s} {'dir_max':>7s} "
          f"{'dirT':>6s} {'Tn':>3s} {'Tr':>4s}")
    print("  N = normal force, T = tangential force, both in newtons. dirT is the mean direction over the samples "
          "with a tangential force of at least 0.2 N; Tn is how many such samples the segment has, Tr how concentrated they are (1 = all the same).")
    summary = {}
    for finger in FINGERS:
        blocks = segments(series[finger])
        total = sum(len(b) for b in blocks)
        all_nf = [v["nf"] for _, v in series[finger]]
        all_tf = [abs(v["tf"]) for _, v in series[finger]]
        valid = [v["dir"] for _, v in series[finger] if v["dir"] != INVALID_DIR]
        directions_contact = [v["dir"] for b in blocks for _, v in b if v["dir"] != INVALID_DIR]
        mean_dir, r = circular_mean(directions_contact)
        hist = Counter(int(d // 45) * 45 for d in directions_contact)
        summary[finger] = {
            "segments": len(blocks), "touch_samples": total, "max_nf": max(all_nf), "max_tf": max(all_tf),
            "valid_dir": len(valid), "total": len(series[finger]), "mean_dir": mean_dir, "r": r,
            "dir_values": directions_contact,
            "hist": ", ".join(f"{k}-{k + 45}:{hist[k]}" for k in sorted(hist)),
        }
        for index, block in enumerate(blocks, start=1):
            dirs = [v["dir"] for _, v in block if v["dir"] != INVALID_DIR]
            md, rr = circular_mean(dirs)
            # Direction is noisy while the forces are small, so also average it over the
            # samples in which the tangential force is at least 0.2 N.
            firm = [v["dir"] for _, v in block if abs(v["tf"]) >= 0.2 and v["dir"] != INVALID_DIR]
            fd, fr = circular_mean(firm)
            print(f"{finger:8s} {index:3d} {block[0][0] - first:8.1f} {block[-1][0] - first:8.1f} "
                  f"{block[-1][0] - block[0][0]:6.1f} {len(block):4d} {max(v['nf'] for _, v in block):6.2f} "
                  f"{median([v['nf'] for _, v in block]):6.2f} {max(abs(v['tf']) for _, v in block):6.2f} "
                  f"{len(dirs):5d} {(f'{md:8.0f}' if md is not None else '       -')} {rr:5.2f} "
                  f"{min(dirs) if dirs else '-':>7} {max(dirs) if dirs else '-':>7} "
                  f"{(f'{fd:6.0f}' if fd is not None else '     -')} {len(firm):3d} {fr:4.2f}")

    print("\n=== 3. totals per finger over the whole recording ===")
    print(f"{'finger':8s} {'segments':>8s} {'touch_s':>8s} {'maxN':>6s} {'maxT':>6s} "
          f"{'dir_valid/total':>16s} {'dir_mean':>8s} {'dir_R':>6s}  direction histogram (45-degree bins)")
    for finger in FINGERS:
        s = summary[finger]
        touch_seconds = s["touch_samples"] * (last - first) / len(samples)
        mean_text = f"{s['mean_dir']:8.0f}" if s["mean_dir"] is not None else "       -"
        valid_text = f"{s['valid_dir']}/{s['total']}"
        print(f"{finger:8s} {s['segments']:8d} {touch_seconds:8.1f} {s['max_nf']:6.2f} {s['max_tf']:6.2f} "
              f"{valid_text:>16s} {mean_text} {s['r']:6.2f}  {s['hist']}")

    print("\n=== 4. are the delta values the change since the previous sample? ===")
    print("ratio = delta / (change of the force in newtons since the previous sample); only samples whose change exceeds 0.02 N")
    for finger in FINGERS:
        row = series[finger]
        for name, delta_name, force_name in (("normal", "nfd", "nf"), ("tangential", "tfd", "tf")):
            ratios, pairs = [], []
            for (t0, v0), (t1, v1) in zip(row, row[1:]):
                change = v1[force_name] - v0[force_name]
                if abs(change) > 0.02:
                    ratios.append(v1[delta_name] / change)
                    pairs.append((change, v1[delta_name]))
            nonzero_delta_idle = sum(1 for t, v in row if not touching(v) and v[delta_name] != 0)
            idle = sum(1 for t, v in row if not touching(v))
            if ratios:
                same_sign = sum(1 for c, d in pairs if c * d > 0)
                print(f"  {finger} {name:10s}: samples {len(ratios):4d}, ratio median {median(ratios):12.0f}, "
                      f"ratio range {min(ratios):12.0f} to {max(ratios):12.0f}, "
                      f"same sign as the change {same_sign}/{len(pairs)}")
            else:
                print(f"  {finger} {name:10s}: no sample with a change above 0.02 N")
            print(f"  {'':8s} {'':10s}  delta non-zero while not touching: {nonzero_delta_idle}/{idle}")

    print("\n=== 5. proximity, per finger ===")
    print(f"{'finger':8s} {'not touching: median':>21s} {'min':>9s} {'max':>9s} | {'touching: median':>16s} {'min':>9s} {'max':>9s} | "
          f"{'onsets':>6s} {'clean':>5s} {'lead median s':>13s} {'lead max s':>10s}")
    print("  An onset is a sample that touches after at least half a second without touching. A clean approach is an onset "
          "before which the proximity reading was still at most 100000 within the last 1.5 s; its lead is the time between "
          "the last such low reading and the force appearing.")
    for finger in FINGERS:
        row = series[finger]
        idle = [v["prox"] for _, v in row if not touching(v)]
        active = [v["prox"] for _, v in row if touching(v)]
        leads, onsets = [], 0
        quiet_since = row[0][0]
        for index, (t, v) in enumerate(row):
            if not touching(v):
                continue
            if t - quiet_since >= 0.5:
                onsets += 1
                low = [tt for tt, w in row[:index] if t - 1.5 <= tt < t and w["prox"] <= 100000]
                if low:
                    leads.append(t - low[-1])
            quiet_since = t
        print(f"{finger:8s} {median(idle):21.0f} {min(idle):9d} {max(idle):9d} | "
              f"{median(active):16.0f} {min(active) if active else 0:9d} {max(active) if active else 0:9d} | "
              f"{onsets:6d} {len(leads):5d} {median(leads) if leads else float('nan'):13.2f} "
              f"{max(leads) if leads else float('nan'):10.2f}")

    print("\n=== 6. temperature and signs ===")
    for finger in FINGERS:
        temps = [v["temp"] for _, v in series[finger]]
        negative_nf = sum(1 for _, v in series[finger] if v["nf"] < 0)
        negative_tf = sum(1 for _, v in series[finger] if v["tf"] < 0)
        hottest = max(temps)
        when = next(t - first for t, v in series[finger] if v["temp"] == hottest)
        print(f"  {finger}: temperature {min(temps)} to {max(temps)} Celsius (median {median(temps):.0f}); "
              f"first read {hottest} at {when:.1f} s; "
              f"negative normal force samples {negative_nf}, negative tangential force samples {negative_tf}")

    print("\n=== 7. joints during the recording ===")
    print(f"{'joint':8s} {'angle_min':>9s} {'angle_max':>9s} {'max_abs_vel':>11s} {'max_abs_cur':>11s} {'error_samples':>13s} {'nonzero_impedance':>16s}")
    for joint, row in joints.items():
        errors = Counter(v["error"] for _, v in row if v["error"])
        print(f"{joint:8s} {min(v['angle'] for _, v in row):9.2f} {max(v['angle'] for _, v in row):9.2f} "
              f"{max(abs(v['velocity']) for _, v in row):11d} {max(abs(v['current']) for _, v in row):11d} "
              f"{str(dict(errors)):>13s} {sum(1 for _, v in row if v['impedance']):16d}")

    header = ["t_s", "finger", "normal_force_N", "normal_force_delta", "tangential_force_N",
              "tangential_force_delta", "direction_deg", "proximity", "temperature_C", "touching"]
    rows_of = {finger: [[round(t - first, 3), finger, v["nf"], v["nfd"], v["tf"], v["tfd"],
                         "" if v["dir"] == INVALID_DIR else v["dir"], v["prox"], v["temp"], int(touching(v))]
                        for t, v in series[finger]] for finger in FINGERS}
    with open("touch_samples.csv", "w", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(header)
        for finger in FINGERS:
            writer.writerows(rows_of[finger])
    for finger in FINGERS:   # the same rows, one file per fingertip
        with open(f"finger_{finger}.csv", "w", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(header)
            writer.writerows(rows_of[finger])
    with open("joint_samples.csv", "w", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["t_s", "joint", "angle_deg", "velocity", "current_mA", "encoder_count", "encoder_raw", "error_code"])
        for joint, row in joints.items():
            for t, v in row:
                writer.writerow([round(t - first, 3), joint, v["angle"], v["velocity"], v["current"],
                                 v["enc_pos"], v["enc_raw"], v["error"]])
    print("\nwrote touch_samples.csv, finger_<name>.csv (one per fingertip) and joint_samples.csv")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "raw.jsonl")
