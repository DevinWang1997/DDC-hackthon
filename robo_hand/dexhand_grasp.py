#!/usr/bin/env python3
"""Grasp an object gently with the DexRobot right hand and keep holding it.

Instead of closing into a fist outright, the hand closes in small steps. A joint
stops as soon as it meets something: it stops short of where it was told to go,
or its fingertip reports more than --force newtons. The joint is then held just
beyond that point (see --squeeze), so the object is gripped without being
squeezed hard. While the grip is held, a fingertip that presses harder than
--force makes its finger ease off. `tighten` then leans the resting joints
further into the object in the impedance grasp mode, which can keep pushing
without tripping the stall protection.

What this cannot do: feel a contact that is not on a fingertip and does not
stop the joint. An object that gives way as fast as a joint closes would be
closed over; the protection against that is the small step (a joint never
pushes with more than one step of position error) and --force.

Run on the S100, next to dexhand_gesture.py:
    python3 dexhand_grasp.py grasp               # close the fingers, then the thumb, around the object
    python3 dexhand_grasp.py grasp --no-thumb    # close the fingers only
    python3 dexhand_grasp.py grasp --hold 60     # and then watch the grip for 60 seconds
    python3 dexhand_grasp.py hold --seconds 600  # keep watching a grip that is already closed
    python3 dexhand_grasp.py tighten --degrees 8 # press harder, in small steps
    python3 dexhand_grasp.py status              # report the grip without changing it
    python3 dexhand_grasp.py release             # open the hand and let go

While the hand holds something, do not run dexhand_gesture.py query or pose: their
feedback request can make the motors let go. Use `status` instead.
"""
import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from dexhand_gesture import (CURRENT, ControlMode, FINGERS, FIST, Hand, HandError, JOINTS, SPEED,  # noqa: E402
                         JointCommand, reset_errors, targets_for)

FINGER_JOINTS = [f"{finger}_{joint}" for finger in FINGERS for joint in ("mcp", "dip")]
FINGER_END = {name: FIST[name[-3:]] for name in FINGER_JOINTS}
THUMB_JOINTS = ["th_mcp", "th_dip"]
THUMB_END = {"th_mcp": 30.0, "th_dip": 30.0}   # further and it lands on folded fingers
FINGER_OF = {f"{finger}_{joint}": finger for finger in FINGERS for joint in ("mcp", "dip")}
FINGER_OF.update({name: "th" for name in THUMB_JOINTS})

SHORT = 1.5          # a joint at rest this far short of its target counts as having arrived;
                     # the hand's firmware cuts a motor that rests further than about this
                     # from a new target for 0.2 s, so the squeeze must stay below it
END_TOL = 3.0        # a joint this close to its final target counts as fully closed
START_TIME = {"finger": 0.15, "thumb": 0.22}   # seconds a joint is given to get going
# (the thumb tip takes about 0.15 s to start; the finger joints about half that)
STEP_TIME = 0.6      # seconds after which a joint that has not reached its target is
                     # held to have met something (a free step takes up to about 0.4 s)
MAX_STEPS = 60       # safety net: 60 steps of 4 degrees is far more than any joint's range
STATE_FILE = Path(__file__).resolve().parent / "grasp_state.json"


class Grasper:
    """Closes joints in small steps, stopping each one as soon as it meets something.

    `hand` has to provide `read()`, `_issue()`, `_watch()` and `clear_errors()`;
    the real Hand and the fake hand in tools/simulate_grasp.py both do.
    """

    def __init__(self, hand, step=4.0, squeeze=1.0, force_limit=1.0, log=print, trace=False,
                 mode=ControlMode.CASCADED_PID):
        self.hand = hand
        self.mode = mode               # see dexhand_gesture.ControlMode
        self.trace = trace              # log every sample of a closing joint
        self.step = step                 # degrees advanced per step
        self.squeeze = squeeze           # how far a joint may lean past the point where it stopped
        self.force_limit = force_limit   # newtons on a fingertip at which its finger stops or eases off
        self.log = log
        self.targets = {}                # joint -> angle it is held at
        self.states = {}                 # joint -> held | closed | blocked | touch | tripped
        self.seen = {}                   # joint -> angle last reported for it
        self.stuck = set()               # joints that could not follow an easing

    def commands(self):
        return {name: JointCommand(position=angle, velocity=SPEED, current=CURRENT)
                for name, angle in self.targets.items()}

    def boards(self):
        return {JOINTS[name][0] for name in self.targets}

    def issue(self):
        """Send every held joint its target, in the control mode this grasper uses."""
        return self.hand._issue(self.commands(), self.mode)

    def start(self, joints):
        """Begin holding every joint in `joints` where it is now. Everything must be at rest."""
        pose = self.hand.read()
        self.hand.clear_errors()   # forget stall errors left over from earlier
        self.targets.update({name: round(pose[name].angle, 1) for name in joints})
        self.states.update(dict.fromkeys(joints, "held"))
        self.seen.update({name: self.targets[name] for name in joints})

    # ---- closing -------------------------------------------------------------------
    def close(self, joints, end):
        """Move each joint towards `end[joint]` until it gets there or is stopped by something."""
        hand = self.hand
        boards = self.boards()   # every held joint is re-issued, so nothing already gripped lets go
        outcome = dict.fromkeys(joints, "closing")
        watch = set(boards)
        self.tripped = []
        steps_taken = 0
        while "closing" in outcome.values():
            steps_taken += 1
            if steps_taken > MAX_STEPS:   # cannot happen unless a joint never makes up its mind
                for name, state in outcome.items():
                    if state == "closing":
                        outcome[name] = "blocked"
                break
            for name in joints:
                if outcome[name] == "closing":
                    self.targets[name] = min(end[name], self.targets[name] + self.step)
            step_started = time.monotonic()
            last_angle, still_for, judged = {}, {}, set()
            handled = set()   # boards that tripped during this step
            started = set()   # joints that have moved at all during this step
            samples = 0
            while True:
                self.issue()
                motors, forces = hand._watch(watch)
                samples += 1
                now = time.monotonic()
                late = now - step_started > STEP_TIME
                for name in joints:
                    if outcome[name] != "closing" or name in judged:
                        continue
                    motor = motors.get(name)
                    if motor is None or motor.error_code:
                        # Its board tripped its stall protection and has gone silent, so
                        # the finger rests on whatever stopped it. Bring the board back at
                        # once. Only a joint that was short of its target is held there; a
                        # joint that was still travelling simply carries on afterwards.
                        board = JOINTS[name][0]
                        if board in handled:
                            continue
                        handled.add(board)
                        self.tripped.append(board)
                        resting = False
                        for other in joints:
                            if JOINTS[other][0] != board or outcome[other] != "closing":
                                continue
                            last = self.seen.get(other)
                            if last is not None and self.targets[other] - last > SHORT:
                                outcome[other] = "blocked"
                                self.targets[other] = round(last + self.squeeze, 1)
                                resting = True
                        if resting and all(outcome[o] != "closing" for o in joints if JOINTS[o][0] == board):
                            watch.discard(board)   # nothing left to watch there
                        self.recover()
                        continue
                    self.seen[name] = round(motor.angle, 1)
                    force = forces.get(FINGER_OF[name], 0.0)
                    if force > self.force_limit:   # felt on the fingertip: react at once
                        outcome[name] = self.stopped(name, motor.angle, force, end)
                        judged.add(name)
                        continue
                    short = self.targets[name] - motor.angle
                    moved = abs(motor.angle - last_angle.get(name, motor.angle)) > 0.3
                    last_angle[name] = motor.angle
                    still_for[name] = 0 if moved else still_for.get(name, 0) + 1
                    if moved:
                        started.add(name)
                    # A joint is judged when it has stopped after moving (or need not
                    # move at all), when it has not got going within START_TIME, or when
                    # the step has taken too long. A joint that has not started yet is
                    # otherwise left alone: some take a moment to get going.
                    stopped_moving = still_for[name] >= 2 and (name in started or short <= SHORT)
                    allowance = START_TIME["thumb" if name in THUMB_JOINTS else "finger"]
                    never_started = name not in started and now - step_started > allowance
                    if stopped_moving or never_started or late:
                        # In place, clearly held up, or out of time: decide now.
                        outcome[name] = self.stopped(name, motor.angle, force, end)
                        judged.add(name)
                if self.trace is True:
                    self.log("      " + "  ".join(
                        f"{n} {motors[n].angle:6.1f} v={motors[n].velocity:6d} "
                        f"short={self.targets[n] - motors[n].angle:5.1f}"
                        for n in joints if n in motors))
                # The step is over once every joint that is still closing has been judged.
                if late or all(name in judged for name in joints if outcome[name] == "closing"):
                    break
                time.sleep(0.03)
            if self.trace == "steps":
                self.log(f"    step {steps_taken:2d}: " + "  ".join(
                    f"{name} {self.seen[name]:5.1f}" for name in joints if name in self.seen))
        self.states.update(outcome)
        for name, state in outcome.items():
            self.log(f"  {name:7s} {state:8s} at {self.seen.get(name, float('nan')):.1f} deg")
        if self.tripped:
            self.log(f"  (the stall protection of board(s) {sorted(set(self.tripped))} tripped "
                     f"{len(self.tripped)} time(s); each time it was cleared at once)")
        return outcome

    def stopped(self, name, angle, force, end):
        """A joint that is not getting anywhere: say whether it is done, and where to hold it."""
        short = self.targets[name] - angle
        if force > self.force_limit:
            self.targets[name] = round(angle - 1.0, 1)   # let the fingertip relax a little
            return "touch"
        if short > SHORT:
            self.targets[name] = round(angle + self.squeeze, 1)
            return "blocked"
        if self.targets[name] >= end[name] - END_TOL:
            return "closed"
        return "closing"

    def recover(self):
        """Bring back a board that tripped its stall protection.

        Such a board stays silent, and its motor lets go, until the error is cleared;
        clearing is safe while other joints are moving (checked on the hand). Every
        held joint then gets its target again.
        """
        self.hand.clear_errors()
        self.issue()

    # ---- pressing harder -----------------------------------------------------------
    def tighten(self, joints, degrees, step=2.0, dwell=0.6, give=6.0):
        """Make joints that rest on the object press harder.

        This uses the impedance grasp mode, which keeps pushing against an object
        instead of cutting the motor as position control does. How hard it pushes
        for a given lean is not known in newtons, so the lean is built up in small
        steps. A joint stops leaning as soon as it has moved `give` degrees from
        where it came to rest (it is pushing into the object or sliding along it),
        and a finger whose fingertip reports more than the force limit is eased
        off. Returns the lean that was added, in degrees.
        """
        boards = self.boards()
        rest = {name: self.seen[name] for name in joints}
        leaning = set(joints)
        added = 0.0
        self.mode = ControlMode.IMPEDANCE_GRASP
        while leaning and added < degrees - 1e-6:
            this_step = min(step, degrees - added)
            for name in leaning:
                self.targets[name] = round(self.targets[name] + this_step, 1)
            added = round(added + this_step, 1)
            until = time.monotonic() + dwell
            while True:
                motors, forces = self.watch_and_ease(boards)
                for finger, force in forces.items():
                    if force > self.force_limit:
                        for name in list(leaning):
                            if FINGER_OF[name] == finger:
                                leaning.discard(name)
                for name in list(leaning):
                    if name in motors and motors[name].angle - rest[name] > give:
                        self.log(f"  {name} has moved {motors[name].angle - rest[name]:.1f} degrees "
                                 f"from where it came to rest: no further lean on it")
                        leaning.discard(name)
                if time.monotonic() >= until:
                    break
                time.sleep(0.1)
            self.log(f"  lean +{added:.0f} deg: " + "  ".join(
                f"{name} {self.seen[name]:.0f} ({motor.current})" for name, motor in motors.items()
                if name in joints) + "   fingertips: " + "  ".join(
                f"{finger} {force:.2f} N" for finger, force in sorted(forces.items())))
        until = time.monotonic() + 3.0   # let a fingertip that is over the limit settle below it
        while time.monotonic() < until:
            motors, forces = self.watch_and_ease(boards)
            if forces and all(force <= self.force_limit for force in forces.values()):
                break
            time.sleep(0.1)
        self.log(f"  added {added:.1f} degrees of lean; still leaning: {sorted(leaning) or 'none'}")
        return added

    # ---- holding -------------------------------------------------------------------
    def watch_and_ease(self, boards):
        """One grip cycle: re-issue the targets, bring back a tripped board, ease off a
        fingertip that presses too hard. Returns ({joint: motor}, {finger: force})."""
        hand = self.hand
        self.issue()
        motors, forces = hand._watch(boards)
        silent = [name for name in self.targets if name not in motors]
        if silent:
            self.log(f"  {silent} stopped answering: clearing the error and holding position")
            for name in silent:
                if name in self.seen:
                    if self.targets[name] < self.seen[name] - 1.0:
                        self.stuck.add(name)   # it was being eased off and could not follow
                    self.targets[name] = self.seen[name]
            hand.clear_errors()
            return {}, {}
        self.seen.update({name: round(motor.angle, 1) for name, motor in motors.items()
                          if name in self.targets})
        for finger, force in forces.items():
            if force > self.force_limit:
                self.log(f"  {finger} fingertip presses {force:.2f} N: easing off")
                self.ease()
        return motors, forces

    def ease(self):
        """Give way by half a degree on every joint that rests on the object.

        It is not only the finger that feels the force that has to give: the object
        may be squeezed between it and the other fingers, so all of them ease.
        A joint is never eased below half a degree, where it would leave its range,
        and a joint that has shown it cannot follow an easing is left alone.
        """
        for name, state in self.states.items():
            if state in ("blocked", "touch") and name not in self.stuck:
                self.targets[name] = max(0.5, round(self.targets[name] - 1.0, 1))

    def hold(self, seconds, report_every=2.0):
        """Keep the grip: re-issue the targets, and ease off a finger whose fingertip presses too hard."""
        boards = self.boards()
        started = time.monotonic()
        next_report = started
        while True:
            motors, forces = self.watch_and_ease(boards)
            now = time.monotonic()
            if now >= next_report or now - started >= seconds:
                next_report = now + report_every
                self.log(f"  t={now - started:3.0f}s {self.summary(motors, forces)}")
            if now - started >= seconds:
                return
            time.sleep(0.1)

    def summary(self, motors, forces):
        grip = []
        for name in sorted(self.targets):
            if self.states.get(name) in ("blocked", "touch"):
                angle = motors[name].angle if name in motors else float("nan")
                grip.append(f"{name} {angle:.0f}")
        touch = "  ".join(f"{finger} {force:.2f} N" for finger, force in sorted(forces.items()))
        return f"touching: {', '.join(grip) or 'nothing'}   fingertips: {touch}"


def save(grasper):
    STATE_FILE.write_text(json.dumps({"targets": grasper.targets, "states": grasper.states,
                                      "force_limit": grasper.force_limit, "mode": grasper.mode}))


def load(hand):
    """Rebuild the grasper from the targets saved by the last `grasp` run."""
    saved = json.loads(STATE_FILE.read_text())
    grasper = Grasper(hand, force_limit=saved.get("force_limit", 1.0), mode=saved.get("mode", ControlMode.CASCADED_PID))
    grasper.targets = saved["targets"]
    grasper.states = saved["states"]
    return grasper


def met_something(outcome):
    """The joints that did not close freely: they rest on the object."""
    return [name for name, state in outcome.items() if state in ("blocked", "touch")]


def cmd_grasp(hand, args):
    grasper = Grasper(hand, step=args.step, squeeze=args.squeeze, force_limit=args.force)
    grasper.start(FINGER_JOINTS if args.no_thumb else FINGER_JOINTS + THUMB_JOINTS)
    print("closing the fingers ...", flush=True)
    outcome = grasper.close(FINGER_JOINTS, FINGER_END)
    if not args.no_thumb:
        if met_something(outcome):
            print("closing the thumb ...", flush=True)
            grasper.close(THUMB_JOINTS, THUMB_END)
        else:
            print("  the fingers met nothing, so the thumb stays where it is", flush=True)
    STATE_FILE.write_text(json.dumps({"targets": grasper.targets, "states": grasper.states,
                                      "force_limit": grasper.force_limit, "mode": grasper.mode}))
    grasper.hold(args.hold)
    return 0


def cmd_hold(hand, args):
    grasper = load(hand)
    if args.force is not None:
        grasper.force_limit = args.force
    grasper.seen.update(grasper.targets)
    grasper.hold(args.hold)
    return 0


def cmd_status(hand, _args):
    grasper = load(hand)
    motors, forces = {}, {}
    for _ in range(6):
        # A board whose motor is pressed against the object may trip its stall
        # protection when the hold is re-issued; it answers again once the error
        # is cleared. Keep going until every joint answers, so that the grip is
        # left intact.
        grasper.issue()
        motors, forces = hand._watch(grasper.boards())
        if all(name in motors for name in grasper.targets):
            break
        hand.clear_errors()
    print(f"  {'joint':7s} {'held at':>7s} {'angle':>7s}  state")
    for name in sorted(grasper.targets):
        angle = motors[name].angle if name in motors else float("nan")
        print(f"  {name:7s} {grasper.targets[name]:7.1f} {angle:7.1f}  {grasper.states.get(name)}")
    print("  fingertips: " + "  ".join(f"{finger} {force:.2f} N" for finger, force in sorted(forces.items())))
    return 0


def cmd_tighten(hand, args):
    grasper = load(hand)
    grasper.seen.update(grasper.targets)
    grasper.issue()
    motors, _ = hand._watch(grasper.boards())
    grasper.seen.update({name: round(motor.angle, 1) for name, motor in motors.items()
                         if name in grasper.targets})
    joints = [name for name in grasper.targets if name in motors]
    if args.force is not None:
        grasper.force_limit = args.force
    print(f"pressing harder with {len(joints)} joints, {args.degrees} degrees of lean at most ...", flush=True)
    grasper.tighten(joints, args.degrees)
    save(grasper)
    grasper.hold(args.hold)
    return 0


def cmd_release(hand, _args):
    reset_errors(hand)
    hand.move(targets_for(), settle=6.0)
    STATE_FILE.unlink(missing_ok=True)
    print("hand is open", flush=True)
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    def grip_options(command, default_hold, default_force):
        command.add_argument("--hold", "--seconds", dest="hold", type=float, default=default_hold,
                             help="seconds to watch the grip; --hold for grasp/tighten, --seconds for hold")
        command.add_argument("--force", type=float, default=default_force,
                             help="newtons on a fingertip at which its finger stops closing or eases off")

    grasp = sub.add_parser("grasp", help="close the hand around the object and hold it")
    grasp.add_argument("--no-thumb", action="store_true", help="close the fingers only")
    grasp.add_argument("--step", type=float, default=4.0, help="degrees advanced per step")
    grasp.add_argument("--squeeze", type=float, default=1.0,
                       help="degrees a joint may lean past the point where it met the object (the firmware cuts a motor that leans more than about 1.5)")

    grip_options(grasp, 20.0, 1.0)
    grasp.set_defaults(run=cmd_grasp)

    hold = sub.add_parser("hold", help="keep watching the current grip")
    grip_options(hold, 60.0, None)   # without --force, keep the limit the grip was made with
    hold.set_defaults(run=cmd_hold)
    tighten = sub.add_parser("tighten", help="press harder: lean the resting joints into the object")
    tighten.add_argument("--degrees", type=float, default=8.0,
                         help="how much lean to add at most (in steps of 2 degrees)")
    grip_options(tighten, 10.0, None)
    tighten.set_defaults(run=cmd_tighten)
    sub.add_parser("status", help="report the current grip").set_defaults(run=cmd_status)
    sub.add_parser("release", help="open the hand and let go").set_defaults(run=cmd_release)

    args = parser.parse_args()
    if args.command in ("hold", "status", "tighten") and not STATE_FILE.exists():
        parser.error(f"there is no grip to {args.command}: {STATE_FILE.name} not found")

    hand = Hand()
    try:
        return args.run(hand, args)
    except HandError as error:
        print(f"ABORTED: {error}", file=sys.stderr, flush=True)
        return 1
    except KeyboardInterrupt:
        print("interrupted: the hand keeps holding", file=sys.stderr, flush=True)
        return 130
    finally:
        hand.close()


if __name__ == "__main__":
    sys.exit(main())
