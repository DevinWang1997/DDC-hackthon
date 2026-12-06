"""Probe a Unitree G1 or request a bounded two-footfall walk with pressure feedback."""

import argparse
import json
import math
import time
from queue import Empty, Full, Queue

from .devices import DeviceError, G1

PRESSURE_TOPIC = "rt/pressuresensorstate"
WALK_FSM = 500
WALK_SECONDS = 3.0


class Footfalls:
    """Count distinct lift/landing cycles using hysteresis and three fresh samples."""

    def __init__(self, release, contact):
        self.release = release
        self.contact = contact
        self.down = [True, True]
        self.streak = [0, 0]
        self.landings = []

    def update(self, loads):
        for foot, load in enumerate(loads):
            transition = load <= self.release if self.down[foot] else load >= self.contact
            self.streak[foot] = self.streak[foot] + 1 if transition else 0
            if self.streak[foot] == 3:
                self.down[foot] = not self.down[foot]
                self.streak[foot] = 0
                if self.down[foot]:
                    self.landings.append(foot)


class PressureReader:
    def __init__(self):
        from unitree_sdk2py.core.channel import ChannelSubscriber
        from unitree_sdk2py.idl.unitree_hg.msg.dds_ import PressSensorState_

        self.samples = Queue(maxsize=1)
        self.reader = ChannelSubscriber(PRESSURE_TOPIC, PressSensorState_)
        self.reader.Init(self.receive)

    def receive(self, sample):
        try:
            self.samples.get_nowait()
        except Empty:
            pass
        try:
            self.samples.put_nowait((time.monotonic(), tuple(sample.pressure)))
        except Full:
            pass

    def read(self, timeout=0.25):
        try:
            received, pressure = self.samples.get(timeout=timeout)
        except Empty as error:
            raise DeviceError("Timed out waiting for G1 foot-pressure telemetry") from error
        if time.monotonic() - received > timeout or len(pressure) != 12 or not all(map(math.isfinite, pressure)):
            raise DeviceError("G1 foot-pressure telemetry was stale or invalid")
        return pressure


def walk_two(robot, loads, release, contact):
    for _ in range(5):
        if min(loads()) < contact:
            raise DeviceError("Both feet must register stable ground contact before walking")
    if robot.fsm() != WALK_FSM:
        raise DeviceError(f"G1 must already be in walking FSM {WALK_FSM}")

    falls = Footfalls(release, contact)
    deadline = time.monotonic() + WALK_SECONDS
    try:
        if robot.client.SetVelocity(0.15, 0.0, 0.0, WALK_SECONDS) != 0:
            raise DeviceError("G1 did not accept the forward command")
        while len(falls.landings) < 2 and time.monotonic() < deadline:
            falls.update(loads())
    finally:
        if robot.client.SetVelocity(0.0, 0.0, 0.0, 1.0) != 0:
            raise DeviceError("G1 did not acknowledge the stop command")

    # The walking controller may complete an in-flight step while stopping.
    settle_until = time.monotonic() + 1.0
    while time.monotonic() < settle_until:
        falls.update(loads())
    if falls.landings not in ([0, 1], [1, 0]) or not all(falls.down):
        raise DeviceError(f"Two alternating landings were not verified: {falls.landings}")
    return ["left" if foot == 0 else "right" for foot in falls.landings]


def channels(value):
    try:
        indices = tuple(map(int, value.split(",")))
    except ValueError as error:
        raise argparse.ArgumentTypeError("Use comma-separated pressure channel indices") from error
    if len(set(indices)) != len(indices) or not all(0 <= n < 12 for n in indices):
        raise argparse.ArgumentTypeError("Pressure channels must be unique indices from 0 to 11")
    return indices


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("probe", "walk"))
    parser.add_argument("--interface", required=True)
    parser.add_argument("--domain", type=int, default=0)
    parser.add_argument("--left", type=channels)
    parser.add_argument("--right", type=channels)
    parser.add_argument("--release", type=float, help="Calibrated per-foot pressure sum at lift-off")
    parser.add_argument("--contact", type=float, help="Calibrated per-foot pressure sum at landing")
    parser.add_argument("--confirm-walk", action="store_true",
                        help="Confirm this is the only G1 on the DDS link, the path is clear, and the stop remote is ready")
    args = parser.parse_args()
    if not 0 <= args.domain <= 232:
        parser.error("DDS domain must be within 0–232")
    if args.mode == "walk":
        if not args.confirm_walk or not args.left or not args.right or set(args.left) & set(args.right):
            parser.error("Walk requires confirmation and calibrated, disjoint left and right pressure channels")
        if (args.release is None or args.contact is None
                or not all(map(math.isfinite, (args.release, args.contact)))
                or not 0 <= args.release < args.contact):
            parser.error("Walk requires calibrated thresholds with 0 <= release < contact")
    try:
        robot = G1(args.interface, args.domain, 3)
        print(json.dumps({"fsm": robot.fsm()}), flush=True)
        pressure = PressureReader()
        try:
            if args.mode == "probe":
                print(json.dumps({"topic": PRESSURE_TOPIC, "pressure": pressure.read(timeout=3)}))
            else:
                robot.client.SetTimeout(0.35)

                def loads():
                    sample = pressure.read()
                    return tuple(sum(sample[i] for i in foot) for foot in (args.left, args.right))

                print(json.dumps({"steps": walk_two(robot, loads, args.release, args.contact)}))
        finally:
            pressure.reader.Close()
    except (RuntimeError, OSError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
