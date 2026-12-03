"""Compile and verify v0.2 motions from one revision of the Spatial API."""

from dataclasses import dataclass, replace

import numpy as np

from harness_standard import GRASP_TCP, vial_origins
from harness_v02_specs import (ACTIVE, ACTIVE_VIAL, DESTINATION, MIX, PICK_HEIGHT, STOCK,
                              TRANSFER_UL, VIAL_JAW, from_xpose, tool_down)
from rebuild_motion import MAX_SAMPLE_DELTA, SAMPLE, Infeasible, Sweep, compile_plan, distance, transfer
from rebuild_scene import CLOSED_JAW, OPEN_JAW
from run_harness_rebuild import verify as verify_legacy
from skills_scene import Frame, MAX_FK_ERROR, PENETRATION_TOLERANCE
from spatial_api import IDENTITY, Occupancy, PlanStamp, SpatialError, require_pose_match

BUFFER = "0"
SKILLS = ("dispense", "pick-place", "chain")


@dataclass(frozen=True)
class Motion:
    stamp: PlanStamp
    frames: tuple[Frame, ...]
    events: tuple[dict, ...]
    metadata: dict
    dock: str | None = None
    source: str = ACTIVE
    destination: str = ACTIVE
    added_ul: int = 0


@dataclass(frozen=True)
class PointCheck:
    frame: Frame
    q: np.ndarray


class SkillSweep(Sweep):
    """Adapter for the v0.1 Cartesian sampler, lifts and A* search."""

    def __init__(self, scene, template, phase, side, tip=False):
        self.scene, self.template, self.phase, self.side = scene, template, phase, side
        self.tip, self.cache, self.issue = tip, {}, ""

    def frame(self, tcp):
        key = tuple(float(value) for value in tcp)
        if key not in self.cache:
            field = "left" if self.side == "L" else "right"
            frame = replace(self.template, phase=self.phase, tip_in_vial=self.tip, **{field: key})
            if frame.vial_held:
                frame = replace(frame, vial=(frame.right[0], frame.right[1], frame.right[2] - PICK_HEIGHT))
            try:
                checks = self.scene.check_frame(frame)
            except Infeasible as error:
                self.cache[key] = None, f"{self.phase}: {error}"
            else:
                q = checks.q_left if self.side == "L" else checks.q_right
                self.cache[key] = PointCheck(frame, np.asarray(q)), ""
        checked, self.issue = self.cache[key]
        return checked


def named_operations(skill, source, destination, buffer):
    if skill == "dispense":
        return (f"dispense:{source}",)
    if skill == "pick-place":
        return (f"pick:{source}", f"place:{destination}")
    if skill == "chain":
        return (f"pick:{source}", f"place:{buffer}", f"dispense:{buffer}", f"pick:{buffer}", f"place:{destination}")
    raise SpatialError(f"Unknown skill {skill}")


def resolve_targets(world, skill, source=ACTIVE, destination=DESTINATION, buffer=BUFFER):
    return {name: world.resolve(MIX, name, "bench") for name in named_operations(skill, source, destination, buffer)}


def target_errors(reference, target):
    return {phase: distance(np.asarray(getattr(reference, phase).xyz), np.asarray(getattr(target, phase).xyz))
            * 1000 for phase in ("approach", "target", "retreat")}


def supported_module(world):
    pose = world.transform("bench", f"module:{MIX}").require(MIX)
    if not np.allclose(pose.rotation, IDENTITY, atol=1e-7, rtol=0):
        raise Infeasible("The reused vertical-tool motion branch requires bench-aligned module geometry")
    return pose


def starting_frame(scene, world, source):
    module = world.modules[MIX]
    vial = module.vials.get(source)
    if vial is None or vial.id != ACTIVE_VIAL or vial.volume_ul is None or vial.closed is not False:
        raise SpatialError(f"Pocket {source} must hold the modeled open vial with known simulated contents")
    pose = supported_module(world)
    slot = world.specs[MIX].slots[source]
    return Frame("home", tuple(scene.homes["L"]), tuple(scene.homes["R"]), pose.xyz,
                 tuple(pose.point(slot.xyz)), OPEN_JAW, vial.volume_ul)


def require_represented_layout(scene, world):
    if world.modules.keys() != {MIX, STOCK}:
        raise SpatialError("Additional or missing modules need corresponding MuJoCo geometry")
    stock = world.modules[STOCK].pose.require(STOCK)
    require_pose_match(from_xpose(scene.workcell.data.body(STOCK)), stock, "Fixed stock rack")
    passengers = {slot: (vial.id, vial.closed) for slot, vial in world.modules[MIX].vials.items() if vial.id != ACTIVE_VIAL}
    if passengers != {str(slot): (f"sample-{slot}", False) for slot in vial_origins() if str(slot) != ACTIVE}:
        raise SpatialError("Static passenger vial inventory differs from the model")
    for name, recorded in world.occupancy.items():
        if recorded.status in (Occupancy.UNKNOWN, Occupancy.BLOCKED):
            raise SpatialError(f"{name} is {recorded.status.value} without geometry in this v0.2 scene")

class SkillBuilder:
    def __init__(self, scene, start, targets):
        self.scene, self.targets = scene, targets
        self.frames, self.events, self.transfers = [start], [], []
        scene.check_frame(start)

    @property
    def current(self):
        return self.frames[-1]

    def state(self, **changes):
        frame = replace(self.current, **changes)
        self.scene.check_frame(frame)
        self.frames.append(frame)

    def event(self, name, **values):
        self.events.append({"event": name, "sample": len(self.frames) - 1, **values})

    def move(self, phase, side, goal, *, transit=False, tip=False):
        start = np.asarray(self.current.left if side == "L" else self.current.right)
        end = np.asarray(goal)
        sweep = SkillSweep(self.scene, self.current, phase, side, tip)
        if transit:
            if sweep.segment(start, end):
                points, method, nodes, grid = (start, end), "linear", 0, None
            else:
                points, method, nodes, grid = transfer(sweep, start, end)
            self.transfers.append({"phase": phase, "method": method, "expanded_nodes": nodes, "grid_mm": grid,
                                   "waypoints_bench_m": [point.tolist() for point in points]})
        else:
            points = (start, end)
        route = sweep.route(points)
        self.frames.extend(item.frame for item in route[1:])
        # Sweep results may come from its IK cache. Readbacks always use the terminal frame.
        self.scene.check_frame(self.current)

    def jaw_to(self, phase, opening):
        for jaw in np.linspace(self.current.jaw, opening, 6)[1:]:
            self.state(phase=phase, jaw=float(jaw))

    def pick(self, slot):
        target = self.targets[f"pick:{slot}"]
        self.move("pick_approach", "R", target.approach.xyz, transit=True)
        self.move("pick_descend", "R", target.target.xyz)
        self.jaw_to("pick_close", VIAL_JAW)
        distances = self.scene.confirm_grip()
        self.state(phase="pick_attach", vial_held=True)
        self.event("vial_attached", slot=slot, finger_surface_distance_mm=distances)
        self.move("pick_lift", "R", target.retreat.xyz)

    def place(self, slot):
        target = self.targets[f"place:{slot}"]
        self.move("place_approach", "R", target.approach.xyz, transit=True)
        self.move("place_lower", "R", target.target.xyz)
        if not self.scene.seat_clear(self.current):
            raise Infeasible(f"Vial cannot seat at {slot}")
        self.state(phase="place_detach", vial_held=False)
        self.event("vial_seated", slot=slot, readback_world=self.scene.read_vial_pose().as_dict())
        self.jaw_to("place_open", OPEN_JAW)
        self.move("place_withdraw", "R", target.retreat.xyz)
        self.move("right_home", "R", self.scene.homes["R"], transit=True)

    def dispense(self, target, ul, slot):
        self.move("dispense_approach", "L", target.approach.xyz, transit=True)
        self.move("dispense_insert", "L", target.target.xyz, tip=True)
        local = self.scene.confirm_insertion(self.current)
        self.state(phase="dispense", volume_ul=self.current.volume_ul + ul)
        self.event("virtual_dispense", slot=slot, dispensed_ul=ul, tip_in_vial_frame_mm=local)
        self.move("dispense_withdraw", "L", target.retreat.xyz, tip=True)
        self.move("left_home", "L", self.scene.homes["L"], transit=True)


def compile_skill(scene, world, skill="chain", *, source=ACTIVE, destination=DESTINATION, buffer=BUFFER,
                  ul=TRANSFER_UL, fixed=None):
    require_represented_layout(scene, world)
    initial = starting_frame(scene, world, source)
    via = named_operations(skill, source, destination, buffer)
    instance = world.modules[MIX]
    if skill != "dispense" and (source == destination or destination in instance.vials):
        raise SpatialError(f"Destination pocket {destination} is occupied")
    if skill == "chain" and (buffer in instance.vials or buffer == destination):
        raise SpatialError(f"Buffer pocket {buffer} is occupied or reserved for final placement")
    added = 0 if skill == "pick-place" else ul
    if (skill != "pick-place" and (type(ul) is not int or not 0 < ul <= world.pipette_ul
                                   or instance.vials[source].closed is not False)):
        raise SpatialError("Dispense requires a known open vial and sufficient simulated pipette inventory")
    if added and initial.volume_ul + added > world.specs[MIX].vial_capacity_ul:
        raise SpatialError("Dispense exceeds nominal vial capacity")
    expected = resolve_targets(world, skill, source, destination, buffer)
    targets = expected if fixed is None else fixed
    for name in via:
        target, current = targets[name], expected[name]
        if target.frame != "bench" or target.side != current.side:
            raise SpatialError(f"{name}: motion needs the assigned arm and a bench-frame pose")
        rotation = tool_down(target.side, (0, 0, 0)).rotation
        if any(not np.allclose(getattr(target, phase).rotation, rotation, atol=1e-7, rtol=0)
               for phase in ("approach", "target", "retreat")):
            raise Infeasible(f"{name}: tool rotation is outside the vertical motion branch")
        if max(target_errors(target, current).values()) > MAX_FK_ERROR * 1000:
            error_mm = target_errors(target, current)["target"]
            raise Infeasible(f"{name}: frozen target misses the current operation by {error_mm:.3f} mm")
    builder = SkillBuilder(scene, initial, targets)
    try:
        if skill == "dispense":
            builder.dispense(targets[via[0]], ul, source)
        else:
            builder.pick(source)
            if skill == "chain":
                builder.place(buffer)
                builder.dispense(targets[f"dispense:{buffer}"], ul, buffer)
                builder.pick(buffer)
            builder.place(destination)
    except Infeasible:
        scene.check_frame(initial)
        raise
    return Motion(world.stamp, tuple(builder.frames), tuple(builder.events),
                  {"skill": skill, "target_mode": "dynamic" if fixed is None else "frozen_D0",
                   "operations": {name: target.as_dict() for name, target in targets.items()},
                   "transits": builder.transfers}, source=source,
                  destination=source if skill == "dispense" else destination, added_ul=added)


def compile_relocation(scene, legacy, world, dock, *, source=ACTIVE):
    initial = starting_frame(scene, world, source)
    seat, stamp = world.plan_docking(MIX, dock)
    require_represented_layout(scene, world)
    expected = world.bench.pose.inverse() @ seat.require(dock)
    if not np.allclose(expected.rotation, IDENTITY, atol=1e-7, rtol=0):
        raise Infeasible("The v0.1 relocation solver cannot execute a rotated Dock")
    if not np.allclose(legacy.docks[dock], expected.xyz, atol=1e-8, rtol=0):
        raise Infeasible("Dock in the simulator differs from the Spatial API")
    grasp = world.resolve(MIX, "carrier_grasp", "bench")
    if not np.allclose(np.subtract(grasp.target.xyz, initial.module), GRASP_TCP, atol=1e-8, rtol=0):
        raise Infeasible("Carrier grasp in the simulator differs from the Spatial API")
    original_docks = legacy.docks
    try:
        legacy.docks = {dock: original_docks[dock]}
        plan = compile_plan(legacy, np.asarray(initial.module))
        if plan.dock != dock:
            raise Infeasible(f"v0.1 transport planner rejected {dock}: {plan.candidates}")
        _, legacy_checks = verify_legacy(legacy, plan)
    finally:
        legacy.docks = original_docks
    offset = np.subtract(initial.vial, initial.module)
    labels = {"approach": "module_approach", "close": "module_close", "carry": "module_carry",
              "open": "module_release", "retreat": "module_retreat"}
    frames, events = [initial], []
    for phase, phase_frames in plan.phases:
        frames.extend(
            replace(initial, phase=labels[phase], right=tuple(row.tcp), module=tuple(row.module),
                    jaw=float(row.jaw), vial=tuple(row.module + offset), carrier_held=phase == "carry")
            for row in phase_frames
        )
        if phase == "close":
            events.append({"event": "carrier_grasp", "sample": len(frames) - 1})
        if phase == "carry":
            events.append({"event": "carrier_at_seat", "sample": len(frames) - 1, "dock": dock})
    return Motion(stamp, tuple(frames), tuple(events),
                  {"from_dock": world.modules[MIX].dock, "to_dock": dock, "candidates": plan.candidates,
                   "legacy_checks": legacy_checks, "spatial_grasp": grasp.as_dict(),
                   "spatial_seat": seat.as_dict()}, dock=dock, source=source, destination=source)


def _transition(previous, frame):
    step = max(distance(np.asarray(getattr(frame, key)), np.asarray(getattr(previous, key)))
               for key in ("left", "right", "module", "vial"))
    if step > SAMPLE + 1e-7:
        raise Infeasible(f"{frame.phase}: Cartesian sampling exceeds {SAMPLE * 1000:g} mm")
    if distance(np.asarray(frame.module), np.asarray(previous.module)) > 1e-8:
        if not (previous.carrier_held and frame.carrier_held
                and np.allclose(np.subtract(frame.vial, frame.module), np.subtract(previous.vial, previous.module),
                                atol=1e-8, rtol=0)):
            raise Infeasible("Carrier or seated vial moved without an attached transport segment")
    elif distance(np.asarray(frame.vial), np.asarray(previous.vial)) > 1e-8 and not (previous.vial_held and frame.vial_held):
        raise Infeasible("Vial moved without an attached transport segment")
    if frame.volume_ul != previous.volume_ul and (frame.phase != "dispense" or not frame.tip_in_vial
                                                   or step > 1e-8 or frame.volume_ul < previous.volume_ul):
        raise Infeasible("Unexpected change in onboard simulated liquid")
    if (frame.carrier_held != previous.carrier_held or frame.vial_held != previous.vial_held) and step > 1e-8:
        raise Infeasible("Attachment changed while geometry was moving")
    return step


def execute(scene, world, motion):
    """Replay and validate every sample before committing the simulated world transition."""
    world.require_current(motion.stamp)
    initial = starting_frame(scene, world, motion.source)
    if initial != motion.frames[0]:
        raise Infeasible("Motion begins outside the current layout")
    samples, events = [], [dict(event) for event in motion.events]
    grasp_events = {event["sample"]: event for event in events if event["event"] in ("carrier_grasp", "vial_attached")}
    dispense_events = {event["sample"]: event for event in events if event["event"] == "virtual_dispense"}
    seating_events = {event["sample"]: event for event in events if event["event"] == "vial_seated"}
    previous, previous_q = initial, None
    clock = max_step = max_joint_step = 0.
    try:
        for index, frame in enumerate(motion.frames):
            step = _transition(previous, frame)
            checks = scene.check_frame(frame)
            q = np.r_[checks.q_left, checks.q_right]
            joint_step = 0. if previous_q is None else float(np.max(np.abs(q - previous_q)))
            if joint_step > MAX_SAMPLE_DELTA + 1e-7:
                raise Infeasible(f"{frame.phase}: discontinuous joint branch")
            if index in grasp_events:
                event = grasp_events[index]
                event["finger_surface_distance_mm"] = scene.confirm_grip(carrier=event["event"] == "carrier_grasp")
            if frame.vial_held and not previous.vial_held and index not in grasp_events:
                scene.confirm_grip()
            if frame.carrier_held and not previous.carrier_held:
                scene.confirm_grip(carrier=True)
            if index in seating_events:
                event = seating_events[index]
                target = scene.read_seat() @ world.specs[MIX].slots[event["slot"]]
                measured = scene.read_vial_pose()
                require_pose_match(target, measured, f"Vial pocket {event['slot']}")
                event["readback_world"] = measured.as_dict()
            if frame.volume_ul != previous.volume_ul:
                local = scene.confirm_insertion(frame)
                event = dispense_events.get(index)
                if event is None or frame.volume_ul - previous.volume_ul != event["dispensed_ul"]:
                    raise Infeasible("Dispense event does not match the trajectory volume")
                event["tip_in_vial_frame_mm"] = local
            if index:
                dwell = .4 if frame.volume_ul != previous.volume_ul else 0.
                clock += max(step / .15, abs(frame.jaw - previous.jaw) * 40., dwell, .005)
            max_step, max_joint_step = max(max_step, step), max(max_joint_step, joint_step)
            samples.append((clock, frame, checks))
            previous, previous_q = frame, q
        if (previous.left != initial.left or previous.right != initial.right or previous.jaw != OPEN_JAW
                or previous.vial_held or previous.carrier_held):
            raise Infeasible("Motion does not end with both arms at home and no object attached")
        if previous.volume_ul - initial.volume_ul != motion.added_ul:
            raise Infeasible("Trajectory volume does not match the requested simulated transfer")
        expected_module = scene.read_seat() if motion.dock else world.modules[MIX].pose.require(MIX)
        expected_vial = expected_module @ world.specs[MIX].slots[motion.destination]
        require_pose_match(expected_vial, scene.read_vial_pose(), "Vial pocket")
        if motion.dock:
            world.commit_docking(motion.stamp, MIX, motion.dock, expected_module)
        else:
            require_pose_match(expected_module, scene.read_seat(), "Module seat")
            world.commit_vial(motion.stamp, MIX, motion.source, motion.destination, ACTIVE_VIAL, motion.added_ul)
    except (Infeasible, SpatialError):
        scene.check_frame(initial)
        raise
    values = [check for _, _, check in samples]
    report = {
        **motion.metadata, "status": "verified_sim", "start_revision": motion.stamp.revision,
        "end_revision": world.stamp.revision, "events": events,
        "checked_samples": len(samples), "trajectory_duration_s": clock,
        "max_cartesian_sample_mm": max_step * 1000, "max_joint_step_deg": float(np.rad2deg(max_joint_step)),
        "min_nominal_joint_margin_deg": min(check.min_joint_margin_deg for check in values),
        "max_fk_error_mm": max(check.max_fk_error_mm for check in values),
        "max_orientation_error_deg": max(check.max_orientation_error_deg for check in values),
        "max_allowed_penetration_mm": PENETRATION_TOLERANCE * 1000,
        "permitted_proxy_contacts": {
            "rack_cavity": sum(check.model_seating_contact_count for check in values),
            "tip_in_open_neck": sum(check.model_tip_contact_count for check in values),
            "carrier_grip": sum(check.carrier_contact_count for check in values),
        },
        "vial_readback_world": scene.read_vial_pose().as_dict(),
        "module_readback_world": scene.read_seat().as_dict(),
    }
    return samples, report


def held_dispense_probe(scene, world, source=ACTIVE):
    """Attempt the direct both-arms handoff with the existing overhead gripper."""
    initial = starting_frame(scene, world, source)
    name = f"pick:{source}"
    builder = SkillBuilder(scene, initial, {name: world.resolve(MIX, name, "bench")})
    try:
        builder.pick(source)
        seated = world.resolve(MIX, f"dispense:{source}", "bench")
        offset = np.subtract(builder.current.vial, initial.vial)
        target = replace(seated, **{
            label: tool_down("L", np.asarray(getattr(seated, label).xyz) + offset)
            for label in ("approach", "target", "retreat")
        })
        # Explicitly inspect the simultaneous goal, even if a route cannot reach it.
        scene.check_frame(replace(builder.current, phase="held_dispense_goal", left=target.target.xyz,
                                  tip_in_vial=True))
        builder.dispense(target, TRANSFER_UL, source)
    finally:
        scene.check_frame(initial)


def legacy_cruise_probe(scene, world, operation):
    """Try the original high-cruise search on a skill transit."""
    initial = starting_frame(scene, world, ACTIVE)
    target = world.resolve(MIX, operation, "bench")
    sweep = SkillSweep(scene, initial, "legacy_cruise", target.side)
    home = initial.left if target.side == "L" else initial.right
    try:
        transfer(sweep, np.asarray(home), np.asarray(target.approach.xyz))
    finally:
        scene.check_frame(initial)
