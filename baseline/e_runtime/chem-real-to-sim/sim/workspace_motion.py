"""Compile continuous sampled motion from Spatial API targets and discrete actions."""

from dataclasses import asdict, dataclass, replace
import numpy as np

from harness_standard import CRUISE, GRASP_TCP, MOTION
from harness_v02_specs import PICK_HEIGHT, VIAL_JAW, tool_down
from rebuild_motion import MAX_SAMPLE_DELTA, SAMPLE, Infeasible, Sweep, distance, lattice_path, shortcut
from rebuild_scene import CLOSED_JAW, OPEN_JAW
from skills_scene import MAX_FK_ERROR
from spatial_api import Pose, require_pose_match
from workspace_domain import ACTIONS, MODULES, Frame, MIX, transition, updated
from workspace_scene import BlockedMotion, CheckedSample


class SearchLimit(RuntimeError):
    def __init__(self, reason, **evidence):
        super().__init__(reason)
        self.evidence = {"kind": "budget", "reason": reason, **evidence}


@dataclass(frozen=True)
class Limits:
    layouts: int = 48
    samples: int = 25000
    astar_per_plane: int = 42

    def __post_init__(self):
        if any(type(value) is not int or value < 0 for value in asdict(self).values()):
            raise ValueError("Search budgets must be nonnegative integers")


class SearchBudget:
    def __init__(self, limits):
        self.limits = limits
        self.layouts = self.samples = self.astar = 0

    def record(self):
        return {"limits": asdict(self.limits), "layouts": self.layouts, "sample_requests": self.samples,
                "astar_expanded": self.astar}

    def visit(self):
        if self.layouts >= self.limits.layouts:
            raise SearchLimit("Workspace layout expansion budget reached")
        self.layouts += 1

    def check(self, scene, frame):
        if self.samples >= self.limits.samples:
            raise SearchLimit("Motion sample budget reached")
        self.samples += 1
        return scene.check(frame)


@dataclass(frozen=True)
class Mark:
    event: str
    object: str
    slot: str | None = None
    dock: str | None = None
    step: int | None = None
    ul: int = 0


@dataclass(frozen=True)
class Sample:
    phase: str
    frame: Frame
    checked: CheckedSample
    mark: Mark | None = None


@dataclass(frozen=True)
class Route:
    samples: tuple[Sample, ...]
    targets: tuple
    transits: tuple

    @property
    def end(self):
        return self.samples[-1].frame

    @property
    def relocations(self):
        return sum(sample.mark is not None and sample.mark.event == "module_seated" for sample in self.samples)

    def summary(self):
        tcp = np.asarray([[sample.frame.tcp(side) for side in ("L", "R")] for sample in self.samples])
        joints = np.asarray([[sample.checked.q(side) for side in ("L", "R")] for sample in self.samples])
        increments = np.linalg.norm(np.diff(tcp, axis=0), axis=2) * 1000
        lengths = dict(zip(("L", "R"), increments.sum(axis=0).tolist(), strict=True))
        clearances = np.asarray([sample.checked.clearance_mm for sample in self.samples])
        return {
            "samples": len(self.samples), "path_mm": sum(lengths.values()), "arm_paths_mm": lengths,
            "max_sample_tcp_mm": float(increments.max(initial=0.)),
            "max_sample_joint_deg": float(np.rad2deg(np.abs(np.diff(joints, axis=0)).max(initial=0.))),
            "min_clearance_mm_capped": float(clearances.min()),
            "mean_clearance_mm_capped": float(clearances.mean()),
            "min_joint_margin_deg": min(s.checked.joint_margin_deg for s in self.samples),
            "max_fk_error_mm": max(s.checked.fk_error_mm for s in self.samples),
            "relocations": self.relocations,
        }


def tcp_delta(first, second, side):
    return distance(np.asarray(first.tcp(side)), np.asarray(second.tcp(side)))


def q_delta(first, second):
    return max(float(np.max(np.abs(np.subtract(first.checked.q(side), second.checked.q(side)))))
               for side in ("L", "R"))


def object_xyz(scene, frame, name):
    if frame.held == name:
        offset = GRASP_TCP if name in MODULES else (0., 0., PICK_HEIGHT)
        return np.subtract(frame.right, offset)
    if name in MODULES:
        return frame.positions[MODULES.index(name)]
    modules = np.asarray([object_xyz(scene, frame, name) for name in MODULES])
    return scene.nominal_bottle(frame, name, modules)


def verify_neighbor(scene, first, sample):
    if (any(tcp_delta(first.frame, sample.frame, side) > SAMPLE + 1e-8 for side in ("R", "L"))
            or q_delta(first, sample) > MAX_SAMPLE_DELTA + 1e-8):
        raise BlockedMotion("Adjacent checked poses violate the 5 mm / 12 degree step limits", kind="continuity",
                            phase=sample.phase, joint_delta_deg=float(np.rad2deg(q_delta(first, sample))))
    before, after = first.frame, sample.frame
    if (before.held, before.seats, before.sample_slots, before.positions) != (
            after.held, after.seats, after.sample_slots, after.positions):
        for name in (*MODULES, *scene.bottles):
            if distance(np.asarray(object_xyz(scene, before, name)), np.asarray(object_xyz(scene, after, name))) > MAX_FK_ERROR:
                raise BlockedMotion("Support or grasp changed with a discontinuous object pose",
                                    kind="continuity", phase=sample.phase, object=name)
    if before.ledger != after.ledger and (sample.mark is None or sample.mark.event not in ("aspirate", "dispense")):
        raise BlockedMotion("Ledger changed outside a checked liquid event", kind="ledger", phase=sample.phase)


@dataclass(frozen=True)
class SweepPoint:
    sample: Sample
    q: np.ndarray


class WorkspaceSweep(Sweep):
    def __init__(self, scene, frame, side, phase, budget):
        self.scene, self.template, self.side = scene, frame, side
        self.phase, self.budget = phase, budget
        self.cache, self.failures, self.issue = {}, [], ""

    def frame(self, tcp):
        key = tuple(map(float, tcp))
        if key not in self.cache:
            frame = self.template.move(self.side, key)
            try:
                checked = self.budget.check(self.scene, frame)
            except BlockedMotion as error:
                evidence = {**error.evidence, "phase": self.phase, "arm": self.side, "tcp_bench_m": key}
                self.failures.append(evidence)
                self.cache[key] = None, str(error)
            else:
                self.cache[key] = SweepPoint(Sample(self.phase, frame, checked), np.asarray(checked.q(self.side))), ""
        point, self.issue = self.cache[key]
        return point

    def reject(self, reason, **details):
        collision = next((record for record in self.failures if record["kind"] == "collision"), None)
        return BlockedMotion(reason, kind="sampled_route", phase=self.phase, arm=self.side,
                             witness=collision or (self.failures[0] if self.failures else None),
                             last_failure=self.issue, **details)


def transit_path(sweep, start, goal, *, carry):
    if sweep.frame(start) is None or sweep.frame(goal) is None:
        raise sweep.reject(f"{sweep.phase}: invalid transit endpoint")
    if not carry and sweep.segment(start, goal):
        return [start, goal], "linear", 0
    lifts = []
    # A carrier must clear the locating pins and descend vertically before it can release.
    minimum = max(start[2], goal[2]) if not carry else max(.107, start[2], goal[2])
    heights = sorted({minimum, *(max(value, minimum) for value in CRUISE)})
    for height in heights:
        high_start, high_goal = (np.array((*point[:2], height)) for point in (start, goal))
        if sweep.segment(start, high_start) is None or sweep.segment(high_goal, goal) is None:
            continue
        if sweep.segment(high_start, high_goal):
            return [start, high_start, high_goal, goal], "lift", 0
        lifts.append((high_start, high_goal))
    capped, expanded = False, 0
    for config in MOTION["search_grids"]:
        spacing = config["step_mm"] * .001
        cap = min(config["max_nodes_per_height"], sweep.budget.limits.astar_per_plane)
        for high_start, high_goal in lifts:
            middle, count = lattice_path(sweep, high_start, high_goal, spacing, cap)
            sweep.budget.astar += count
            expanded += count
            if middle:
                return [start, *shortcut(sweep, middle), goal], f"A* {config['step_mm']} mm", expanded
            capped |= count >= cap
    error = sweep.reject(f"{sweep.phase}: no route in the sampled lift/lattice family", astar_expanded=expanded)
    if capped:
        raise SearchLimit(f"{sweep.phase}: A* expansion budget reached", motion=error.evidence)
    raise error


class Builder:
    def __init__(self, scene, start, budget):
        self.scene, self.budget = scene, budget
        self.samples = [Sample("start", start, budget.check(scene, start))]
        self.targets, self.transits = [], []

    @property
    def current(self):
        return self.samples[-1].frame

    def add(self, sample):
        verify_neighbor(self.scene, self.samples[-1], sample)
        self.samples.append(sample)

    def state(self, phase, *, frame=None, mark=None, **changes):
        frame = replace(self.current if frame is None else frame, **changes)
        self.add(Sample(phase, frame, self.budget.check(self.scene, frame), mark))

    def move(self, phase, side, xyz, *, transit=False, carry=False, tip=None):
        start, goal = np.asarray(self.current.tcp(side)), np.asarray(xyz)
        if self.current.tip != tip:
            self.state(f"{phase}_context", tip=tip)
        if distance(start, goal) <= 1e-10:
            return
        sweep = WorkspaceSweep(self.scene, self.current, side, phase, self.budget)
        points = [start, goal]
        if transit:
            points, method, nodes = transit_path(sweep, start, goal, carry=carry)
            self.transits.append({"phase": phase, "method": method, "astar_expanded": nodes,
                                  "tcp_waypoints_bench_m": [point.tolist() for point in points]})
        try:
            points_checked = sweep.route(points)
        except Infeasible as error:
            raise sweep.reject(f"{phase}: failed sampled segment") from error
        for checked in points_checked[1:]:
            self.add(checked.sample)

    def jaw(self, phase, opening, name):
        for value in np.linspace(self.current.jaw, opening, 6)[1:]:
            self.state(phase, jaw=float(value), grip=name)

    def target(self, module, name):
        target = self.scene.spatial.target(self.current, module, name)
        rotation = tool_down(target.side, (0., 0., 0.)).rotation
        if not all(np.allclose(getattr(target, key).rotation, rotation, atol=1e-7, rtol=0)
                   for key in ("approach", "target", "retreat")):
            raise BlockedMotion("Tool entry orientation exceeds the supported vertical branch", kind="orientation",
                                module=module, operation=name)
        record = target.as_dict()
        record.pop("revision")
        self.targets.append(record)
        return target

    def checked_data(self):
        checked = self.samples[-1].checked
        self.scene.apply(self.scene.data, self.current, checked.q_left, checked.q_right)
        return self.scene.data

    def recover_left(self):
        if self.current.tip:
            module, slot = self.current.tip
            operation = "aspirate" if module != MIX else "dispense"
            target = self.target(module, f"{operation}:{slot}")
            current = self.current.left
            z = max(current[2], target.retreat.xyz[2])
            self.move("recover_tip_axially", "L", (*current[:2], z), tip=self.current.tip)
            self.state("recover_tip_clear", tip=None)
        self.move("recover_left_home", "L", self.scene.homes["L"], transit=True)

    def recover_right(self):
        if self.current.held:
            return
        if self.current.grip:
            name = self.current.grip
            self.jaw("recover_open_grip", OPEN_JAW, name)
            self.state("recover_release_context", grip=None)
            x, y, z = self.current.right
            self.move("recover_right_axially", "R", (x, y, z + (.089 if name in MODULES else .072)))
        self.move("recover_right_home", "R", self.scene.homes["R"], transit=True)

    def relocate(self, module, dock):
        self.recover_left()
        idx = MODULES.index(module)
        seat = self.scene.spatial.support(self.current, module, dock)
        if self.current.held != module:
            self.recover_right()
            target = self.target(module, "carrier_grasp")
            self.move("module_approach", "R", target.approach.xyz, transit=True)
            self.move("module_descend", "R", target.target.xyz)
            self.jaw("module_close", CLOSED_JAW, module)
            self.scene.confirm_grip(self.checked_data(), module)
            self.state("module_attach", held=module, seats=updated(self.current.seats, idx, None),
                       mark=Mark("module_attached", module, dock=self.current.seats[idx]))
        at_seat = np.add(seat, GRASP_TCP)
        self.move("module_carry", "R", at_seat, transit=True, carry=True)
        data = self.checked_data()
        expected = self.scene.spatial.bench.pose @ Pose(seat)
        require_pose_match(expected, self.scene.read_position(data, module), f"{dock} held seat")
        self.state("module_seat", held=None, seats=updated(self.current.seats, idx, dock),
                   positions=updated(self.current.positions, idx, seat), mark=Mark("module_seated", module, dock=dock))
        self.jaw("module_release", OPEN_JAW, module)
        self.state("module_release_clear", grip=None)
        self.move("module_retract", "R", at_seat + (0., 0., .089))
        self.move("module_right_home", "R", self.scene.homes["R"], transit=True)
        return self.route()

    def skill(self, step, index):
        target = self.target(step.module, step.operation)
        side = target.side
        self.move(f"{step.action}_approach", side, target.approach.xyz, transit=True)
        if step.action in ("pick", "place"):
            self.move(f"{step.action}_target", side, target.target.xyz)
            if step.action == "pick":
                self.jaw("vial_close", VIAL_JAW, step.vial)
                self.scene.confirm_grip(self.checked_data(), step.vial)
            else:
                expected = self.scene.spatial.bench.pose @ Pose(
                    object_xyz(self.scene, transition(self.current, step, self.scene.scenario), step.vial))
                require_pose_match(expected, self.scene.read_position(self.checked_data(), step.vial), "Held sample seat")
            frame = transition(self.current, step, self.scene.scenario)
            event = "vial_attached" if step.action == "pick" else "vial_seated"
            self.state(event, frame=frame, mark=Mark(event, step.vial, slot=step.slot, step=index))
            if step.action == "place":
                self.jaw("vial_open", OPEN_JAW, step.vial)
                self.state("vial_release_clear", grip=None)
            self.move(f"{step.action}_retreat", side, target.retreat.xyz)
            if step.action == "place":
                self.move("right_home", side, self.scene.homes[side], transit=True)
            return
        permit = (step.module, step.slot)
        self.move(f"{step.action}_enter_neck", side, target.target.xyz, tip=permit)
        self.scene.confirm_tip(self.checked_data(), self.current)
        frame = transition(self.current, step, self.scene.scenario)
        bottle = self.scene.tip_bottle(self.current)
        self.state(step.action, frame=frame, mark=Mark(step.action, bottle, slot=step.slot, step=index, ul=step.ul))
        self.move(f"{step.action}_withdraw", side, target.retreat.xyz, tip=permit)
        self.move("left_home", side, self.scene.homes[side], transit=True)

    def route(self):
        return Route(tuple(self.samples), tuple(self.targets), tuple(self.transits))


def compile_skill_chain(scene, frame, protocol, cursor, budget):
    builder = Builder(scene, frame, budget)
    builder.recover_left()
    builder.recover_right()
    for index, step in enumerate(protocol.steps[cursor:], cursor):
        builder.skill(step, index)
    return builder.route()


def screen_endpoints(scene, frame, protocol, cursor, budget):
    """Check named waypoints individually without testing the links or gripper sweep."""
    for step in protocol.steps[cursor:]:
        target = scene.spatial.target(frame, step.module, step.operation)
        side = ACTIONS[step.action][0]
        after = transition(frame, step, scene.scenario)
        for phase in ("approach", "target", "retreat"):
            state = after if phase == "retreat" else frame
            pose = getattr(target, phase)
            if step.action == "pick" and phase == "retreat":
                state = replace(state, jaw=VIAL_JAW, grip=step.vial)
            if step.action == "place" and phase == "retreat":
                state = replace(state, jaw=OPEN_JAW, grip=None)
            if step.action in ("aspirate", "dispense") and phase == "target":
                state = replace(state, tip=(step.module, step.slot))
            state = state.move(side, pose.xyz).move("L" if side == "R" else "R",
                                                        scene.homes["L" if side == "R" else "R"])
            try:
                budget.check(scene, state)
            except BlockedMotion as error:
                raise BlockedMotion(f"Isolated {step.operation} {phase}: {error}", kind="endpoint",
                                    operation=step.operation, phase=phase, witness=error.evidence) from error
        frame = replace(after, jaw=VIAL_JAW if after.held else OPEN_JAW, grip=after.held, tip=None)
