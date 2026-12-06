#!/usr/bin/env python3
"""Exercise the grip logic of dexhand_grasp.py against a fake hand (no hardware).

The fake hand has joints that move quickly towards their targets unless an
object is in the way. It also imitates the real firmware: a motor that is kept
more than SHORT degrees from its target for 0.2 s trips its stall protection
and its board falls silent.

    python3 tools/simulate_grasp.py
"""
import sys
import types
from pathlib import Path
from typing import NamedTuple

ROOT = Path(__file__).resolve().parent.parent / "robo_hand"   # where the two programs live


class JointCommand(NamedTuple):
    position: float
    current: int | None = None
    velocity: int | None = None


def stub(name, **attributes):
    module = types.ModuleType(name)
    for key, value in attributes.items():
        setattr(module, key, value)
    sys.modules[name] = module


# The SDK only exists on the S100; the grip logic needs nothing but JointCommand.
stub("pyzlg_dexhand", JointCommand=JointCommand, RightDexHand=object, ZCANWrapper=object,
     ControlMode=types.SimpleNamespace(CASCADED_PID=0x44, IMPEDANCE_GRASP=0x77))
stub("pyzlg_dexhand.dexhand_protocol")
stub("pyzlg_dexhand.dexhand_protocol.messages", process_message=None)
stub("pyzlg_dexhand.zcan", ZCANMessageInfo=object, ZCANMessageType=types.SimpleNamespace(SINGLE=1))

sys.path.insert(0, str(ROOT))
import dexhand_grasp as grasp  # noqa: E402
from dexhand_gesture import JOINTS  # noqa: E402


class FakeHand:
    """Joints move up to 25 degrees per sample, except where `stops` says an object is in the way."""

    def __init__(self, stops=None, yields=0.0, touch_at=None, latency=0):
        self.latency = latency            # samples a joint waits before it starts moving
        self.waiting = {}                 # joint -> samples still to wait
        self.stops = stops or {}          # joint -> angle at which it meets the object
        self.yields = yields              # how far a joint may creep into the object per sample
        self.touch_at = touch_at or {}    # finger -> DIP angle at which its fingertip starts to feel
        self.always_trip = False          # trip at once, to exercise the recovery path
        self.angle = {name: 1.0 for name in JOINTS}
        self.target = dict(self.angle)
        self.enabled = set()
        self.mode = None
        self.extra_force = {}
        self.tripped = set()              # joints whose board is silent
        self.pushing = {}                 # joint -> samples in a row it has been far from its target
        self.clears = 0

    def read(self):
        return {name: types.SimpleNamespace(angle=a, velocity=0, error_code=0) for name, a in self.angle.items()}

    def _issue(self, commands, mode=None):
        self.mode = {0x44: "position", 0x77: "impedance"}.get(mode, mode)
        for name, command in commands.items():
            if command.position != self.target.get(name):
                self.waiting[name] = self.latency
            self.target[name] = command.position
            self.enabled.add(name)

    def clear_errors(self):
        self.clears += 1
        self.tripped.clear()
        self.pushing.clear()
        return [0, 1, 2, 3, 4, 5]   # the boards that acknowledged, like the real hand

    def _watch(self, boards, timeout=0.25):
        motors, forces = {}, {}
        for name in sorted(self.enabled):
            if JOINTS[name][0] not in boards or name in self.tripped:
                continue
            if self.waiting.get(name, 0) > 0:
                self.waiting[name] -= 1
            goal = self.target[name] if not self.waiting.get(name) else self.angle[name]
            stop = self.stops.get(name)
            resisted = stop is not None and goal > stop
            if resisted:
                goal = min(goal, max(self.angle[name], stop) + self.yields)
                if self.mode == "impedance":   # the mode keeps pushing without tripping
                    goal, resisted = self.angle[name], False
            change = max(-25.0, min(25.0, goal - self.angle[name]))
            self.angle[name] = round(self.angle[name] + change, 3)
            error = self.target[name] - self.angle[name]
            if self.mode == "impedance" and stop is not None and self.target[name] > stop + 1.5 \
                    and name.endswith("_dip"):
                # In the fake hand the fingertip of a finger whose tip rests on the
                # object feels 0.2 N per degree of lean (the real hand is not known).
                self.extra_force[name[:2]] = 0.2 * (self.target[name] - stop - 1.5)
            # Like the real firmware: a motor that is not moving while it is further
            # than SHORT from its target is cut after 0.2 s and its board goes silent.
            if abs(change) <= 0.05 and error > grasp.SHORT and self.mode != "impedance":
                self.pushing[name] = self.pushing.get(name, 0) + 1
                if self.always_trip or self.pushing[name] * 0.04 >= 0.2:
                    self.tripped.update(j for j in JOINTS if JOINTS[j][0] == JOINTS[name][0])
            else:
                self.pushing[name] = 0
            # A free joint reports high speed; one that is held up reports little.
            speed = 30000 if abs(change) >= 1 else abs(change) * 3000
            if abs(change) <= 0.05:
                speed = 26000 if self.waiting.get(name) else 5000 if error > grasp.SHORT else 0
            motors[name] = types.SimpleNamespace(angle=self.angle[name], velocity=speed,
                                                 error_code=0, current=40 if abs(change) > 0.05 else 0)
        for finger, touch_at in self.touch_at.items():
            forces[finger] = round(max(0.0, self.angle[f"{finger}_dip"] - touch_at) * 0.5, 3)
        for finger, force in self.extra_force.items():
            forces[finger] = round(forces.get(finger, 0.0) + force, 3)
        return motors, forces


def run(label, hand, joints, end, **options):
    print(f"--- {label}")
    grasper = grasp.Grasper(hand, log=lambda line: print("   ", line), **options)
    grasper.start(joints)
    outcome = grasper.close(joints, end)
    motors, forces = hand._watch(grasper.boards())
    print("    outcome:", outcome)
    print("    targets:", {n: round(a, 1) for n, a in grasper.targets.items() if n in joints})
    print("    angles :", {n: round(motors[n].angle, 1) for n in joints if n in motors})
    return grasper, outcome, motors


def check(condition, message):
    print("    PASS" if condition else "    FAIL", message)
    if not condition:
        globals()["failures"] = globals().get("failures", 0) + 1


fingers, end = grasp.FINGER_JOINTS, grasp.FINGER_END
failures = 0

# 1. A cup lying in the palm: the finger bases meet it, the tips curl on freely.
cup = {f"{f}_mcp": 44.0 + 2 * i for i, f in enumerate(("ff", "mf", "rf", "lf"))}
hand = FakeHand(stops=cup)
grasper, outcome, motors = run("cup in the palm", hand, fingers, end)
check(all(outcome[f"{f}_mcp"] == "blocked" for f in ("ff", "mf", "rf", "lf")), "finger bases stop at the cup")
check(all(outcome[f"{f}_dip"] == "closed" for f in ("ff", "mf", "rf", "lf")), "finger tips still close")
check(max(motors[f"{f}_mcp"].angle - cup[f"{f}_mcp"] for f in ("ff", "mf", "rf", "lf")) <= 0.01,
      "no finger goes into the cup")
check(all(abs(grasper.targets[f"{f}_mcp"] - (cup[f"{f}_mcp"] + grasper.squeeze)) < 0.11
            for f in ("ff", "mf", "rf", "lf")),
      f"each base leans exactly {grasper.squeeze:.0f} degree past the cup")
check(not hand.tripped, f"no board is left tripped (cleared {hand.clears - 1} time(s) on the way)")

# 2. An object that gives way as fast as a joint closes cannot be felt unless it is
#    under a fingertip. That is a known limit of the grip logic (see the module
#    docstring), so it is not a pass/fail scenario here.

# 3. Only the fingertip touches, and it starts to feel force.
hand = FakeHand(touch_at={"ff": 40.0, "mf": 40.0}, stops={f"{f}_dip": 50.0 for f in ("rf", "lf")})
grasper, outcome, motors = run("fingertips feel the object", hand, fingers, end)
check(outcome["ff_dip"] == "touch" and outcome["mf_dip"] == "touch", "fingers stop when the fingertip feels > 1 N")
grasper.hold(0.6)
motors, forces = hand._watch(grasper.boards())
check(forces["ff"] <= 1.0 and forces["mf"] <= 1.0, f"the fingertip force eases back below 1 N (now {forces['ff']} N)")
check(outcome["rf_dip"] == "blocked" and outcome["lf_dip"] == "blocked", "other contacts are found too")

# 4. Nothing in the hand.
hand = FakeHand()
grasper, outcome, motors = run("nothing in the hand", hand, fingers, end)
check(set(outcome.values()) == {"closed"}, "every joint closes completely")
check(not hand.tripped, "nothing trips")

# 5. A board that trips anyway must be brought back and held where it stopped.
hand = FakeHand(stops={f"{f}_mcp": 35.0 for f in ("ff", "mf", "rf", "lf")})
hand.always_trip = True
grasper, outcome, motors = run("board trips on a very stiff contact", hand, fingers, end)
check(hand.clears >= 1 and not hand.tripped, "the error is cleared")
check(all(n in motors for n in fingers), "every joint answers again")
check(all(abs(motors[f"{f}_mcp"].angle - 35.0) < 0.5 for f in ("ff", "mf", "rf", "lf")),
      "and holds where it met the object")

# 6. The thumb closes afterwards without letting go of what the fingers hold.
stops = {f"{f}_mcp": 45.0 for f in ("ff", "mf", "rf", "lf")}
stops.update({"th_mcp": 22.0, "th_dip": 20.0})
hand = FakeHand(stops=stops)
grasper, outcome, motors = run("fingers, then the thumb", hand, fingers, end)
grasper.start(grasp.THUMB_JOINTS)   # as cmd_grasp does before anything moves
thumb = grasper.close(grasp.THUMB_JOINTS, grasp.THUMB_END)
motors, _ = hand._watch(grasper.boards())
check(outcome["ff_mcp"] == "blocked" and thumb["th_mcp"] == "blocked" and thumb["th_dip"] == "blocked",
      "thumb stops at the object")
check(all(abs(motors[f"{f}_mcp"].angle - 45.0) < 0.5 for f in ("ff", "mf", "rf", "lf")),
      "the fingers keep their grip while the thumb closes")

# 7. Every command of the script's command line, run end to end against the fake hand.
class CommandLineHand(FakeHand):
    """The fake hand plus what the command line needs of a real one."""

    def close(self):
        pass

    def move(self, targets, settle=6.0, **_):
        for name, angle in targets.items():
            self.angle[name] = angle
            self.target[name] = angle
        return {n: types.SimpleNamespace(angle=a, velocity=0, error_code=0) for n, a in self.angle.items()}


def run_command_line(argv):
    saved_argv, saved_hand = sys.argv, grasp.Hand
    sys.argv, grasp.Hand = ["dexhand_grasp.py"] + argv, CommandLineHand
    try:
        return grasp.main()
    finally:
        sys.argv, grasp.Hand = saved_argv, saved_hand


grasp.STATE_FILE.unlink(missing_ok=True)
check(run_command_line(["grasp", "--no-thumb", "--hold", "0.3", "--step", "20"]) == 0, "grasp runs end to end")
check(grasp.STATE_FILE.exists(), "grasp saves the grip")
check(run_command_line(["status"]) == 0, "status runs")
check(run_command_line(["hold", "--seconds", "0.3", "--force", "2"]) == 0, "hold runs")
check(run_command_line(["tighten", "--degrees", "4", "--hold", "0.3"]) == 0, "tighten runs")
check(run_command_line(["release"]) == 0 and not grasp.STATE_FILE.exists(), "release runs and forgets the grip")

# 8. Pressing harder: the lean is built up in small steps and stops at the force limit,
#    at the movement limit, or at the requested amount.
stops = {f"{f}_dip": 20.0 for f in ("ff", "mf", "rf", "lf")}
hand = FakeHand(stops=stops)
hand.angle.update({f"{f}_mcp": 30.0 for f in ("ff", "mf", "rf", "lf")})
hand.angle.update({f"{f}_dip": 20.0 for f in ("ff", "mf", "rf", "lf")})
grasper = grasp.Grasper(hand, log=lambda line: None, mode="impedance")
grasper.start(fingers)
grasper.states.update({n: "blocked" for n in fingers})
added = grasper.tighten(fingers, 20.0, step=2.0, dwell=0.05)
motors, forces = hand._watch(grasper.boards())
check(0 < added < 20.0, f"the lean stops before the requested amount once a finger objects (added {added})")
check(all(force <= 1.0 for force in forces.values()), f"no fingertip presses more than 1 N ({forces})")
check(not hand.tripped, "nothing trips in impedance mode")
check(grasper.mode == grasp.ControlMode.IMPEDANCE_GRASP, "the grip is now held in impedance mode")

# 8. Joints that take a moment to start moving must not be mistaken for blocked ones.
hand = FakeHand(latency=3)
grasper, outcome, motors = run("joints that start slowly", hand, fingers, end)
check(set(outcome.values()) == {"closed"}, "every joint still closes completely")
check(not hand.tripped, "nothing trips")

print(f"\n{'all checks passed' if not failures else str(failures) + ' check(s) failed'}")
sys.exit(1 if failures else 0)
