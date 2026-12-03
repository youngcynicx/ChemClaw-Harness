"""Structured simulation-only tools, revision checks and execution recovery."""

from dataclasses import asdict
from functools import wraps
from threading import RLock
from time import perf_counter
from uuid import uuid4

import mujoco
import numpy as np

from rebuild_scene import OPEN_JAW
from replay import read_timeline
from scene import Workcell
from spatial_api import PlanStamp, Pose, SpatialError, StalePlan, require_pose_match
from workspace_compiler import METHODS, error_evidence, inventory_feasible, search
from workspace_domain import ACTIONS, MODULES, PAYLOAD_MM, SAMPLES, Protocol, Scenario, transition
from workspace_motion import (Limits, Sample, SearchBudget, SearchLimit, compile_skill_chain, object_xyz,
                              q_delta, verify_neighbor)
from workspace_scene import BlockedMotion, WorkspaceScene


def locked(method):
    @wraps(method)
    def call(self, *args, **kwargs):
        with self.lock:
            return method(self, *args, **kwargs)
    return call


class Interrupted(RuntimeError):
    def __init__(self):
        super().__init__("Injected simulator stop before the next sample")
        self.evidence = {"kind": "interruption", "reason": str(self), "source": "deterministic test injection"}


class RunLog:
    def __init__(self, live, initial, capture, interrupt):
        self.rows = [] if capture else None
        self.interrupt = interrupt
        self.n = self.clock = 0
        self.last_tcp = self.tools(live)
        self.path = np.zeros(2)
        self.max_step = self.max_angle = 0.
        self.clearance = float("inf")
        self.relocated = self.layout_completed = 0
        self.events, self.checkpoints, self.recoveries = [], [], []
        self.add_row(live, initial, "start")

    @staticmethod
    def tools(data):
        return np.array([data.site(f"{side}_tool").xpos for side in ("L", "R")])

    def add_row(self, data, sample, segment):
        if self.rows is not None:
            self.rows.append({"t_s": self.clock, "segment": segment, "phase": sample.phase,
                              "frame": asdict(sample.frame), "q_left_rad": sample.checked.q_left,
                              "q_right_rad": sample.checked.q_right,
                              "event": asdict(sample.mark) if sample.mark else None})

    def applied(self, data, previous, sample, segment):
        self.n += 1
        tcp = self.tools(data)
        d = np.linalg.norm(tcp - self.last_tcp, axis=1)
        self.last_tcp = tcp
        self.path += d * 1000
        self.max_step = max(self.max_step, float(d.max() * 1000))
        self.max_angle = max(self.max_angle, float(np.rad2deg(q_delta(previous, sample))))
        self.clearance = min(self.clearance, sample.checked.clearance_mm)
        dwell = .42 if sample.mark and sample.mark.event in ("aspirate", "dispense") else 0.
        self.clock += max(float(d.max()) / .15, abs(sample.frame.jaw - previous.frame.jaw) * 40., dwell, .006)
        self.add_row(data, sample, segment)

    def metrics(self):
        return {"applied_samples": self.n, "path_mm": float(self.path.sum()),
                "arm_paths_mm": dict(zip(("L", "R"), self.path.tolist(), strict=True)),
                "max_measured_tcp_step_mm": self.max_step, "max_joint_step_deg": self.max_angle,
                "min_clearance_mm_capped": self.clearance if self.n else None,
                "relocations": self.relocated, "layout_reached": bool(self.layout_completed),
                "simulated_motion_s": self.clock}


class HarnessAgent:
    """A single session. Plan handles belong to its world revision and protocol cursor."""

    def __init__(self, scenario=Scenario(), *, cell=None):
        self.lock = RLock()
        self.scene = WorkspaceScene(cell or Workcell(read_timeline()), scenario)
        self.live = mujoco.MjData(self.scene.model)
        self.frame = self.scene.initial_frame()
        self.scene.apply(self.live, self.frame, self.scene.solve("L", self.frame.left),
                         self.scene.solve("R", self.frame.right))
        self.world_id, self.revision = uuid4(), 0
        self.active_protocol, self.cursor = None, 0
        self.protocols, self.plans, self.runs = {}, {}, {}

    @property
    def stamp(self):
        return PlanStamp(self.world_id, self.revision)

    def version(self):
        return {"world_id": str(self.world_id), "revision": self.revision, "cursor": self.cursor}

    @locked
    def observe_scene(self):
        frame = self.frame
        occupancy = {name: {"status": "blocked" if name in self.scene.scenario.blocked else "free", "holder": None}
                     for name in self.scene.spatial.docks}
        for module, dock in zip(MODULES, frame.seats, strict=True):
            if dock:
                occupancy[dock] = {"status": "seated", "holder": module}
        return {"status": "observed_sim", "evidence": {
            **self.version(), "scenario_id": self.scene.scenario.id, "active_protocol": self.active_protocol,
            "sample_slots": dict(zip(SAMPLES, frame.sample_slots, strict=True)), "held": frame.held,
            "gripper_context": frame.grip, "tip_context": frame.tip, "jaw_m": frame.jaw,
            "ledger": frame.ledger.record(), "occupancy": occupancy,
            "modules": {name: {"dock": dock, "pose": self.scene.read_position(self.live, name).as_dict(),
                               "support": "held" if frame.held == name else "seated"}
                        for name, dock in zip(MODULES, frame.seats, strict=True)},
            "vial_poses": {name: self.scene.read_position(self.live, name).as_dict() for name in self.scene.bottles},
            "arm_tcp_world_m": {side: self.live.site(f"{side}_tool").xpos.tolist() for side in ("L", "R")},
            "arm_q_rad": {side: self.live.qpos[self.scene.joints[side]].tolist() for side in ("L", "R")},
            "obstacles": [asdict(item) for item in self.scene.scenario.obstacles],
            "provenance": "MuJoCo MjData pose/FK readback plus the discrete liquid and ownership ledger",
        }}

    @locked
    def query_modules(self):
        observed = self.observe_scene()["evidence"]
        spatial = self.scene.spatial
        return {"status": "ok", "evidence": {**self.version(), "modules": {
            name: {
                **observed["modules"][name], "mesh": spec.mesh_asset, "payload_envelope_mm": PAYLOAD_MM[name],
                "grasp_tcp_local_m": spec.operations["carrier_grasp"].target.xyz,
                "compatible_docks": [dock.id for dock in spatial.docks.values() if dock.accepts(name)],
                "mount_yaws_deg": [0], "slots": {key: pose.as_dict() for key, pose in spec.slots.items()},
                "operations": sorted(spec.operations),
            } for name, spec in spatial.modules.items()
        }, "docks": {dock.id: {**asdict(dock), **observed["occupancy"][dock.id]} for dock in spatial.docks.values()},
        "ledger": observed["ledger"], "tools": {"R": "parallel-finger gripper", "L": "simulated pipette"}}}

    @locked
    def compile_protocol(self, raw):
        try:
            protocol = Protocol.parse(raw)
        except (ValueError, TypeError) as error:
            return {"status": "invalid_input", "evidence": error_evidence(error)}
        self.protocols[protocol.id] = protocol
        return {"status": "compiled", "protocol_id": protocol.id, "evidence": {
            **self.version(), "normal_form": protocol.as_dict(),
            "modules": sorted({step.module for step in protocol.steps}),
            "tools": sorted({"gripper" if ACTIONS[step.action][0] == "R" else "pipette" for step in protocol.steps}),
            "ordered_operations": [step.operation for step in protocol.steps],
        }}

    @locked
    def plan_workspace(self, protocol_id, method="joint", limits=Limits()):
        protocol = self.protocols.get(protocol_id) if isinstance(protocol_id, str) else None
        if protocol is None or method not in METHODS or not isinstance(limits, Limits):
            return {"status": "invalid_input", "evidence": {"reason": "Unknown protocol, method or budget"}}
        if self.active_protocol is not None and self.active_protocol != protocol.id:
            return {"status": "invalid_input", "evidence": {"reason": "Resume the active protocol first", **self.version()}}
        decision = search(self.scene, self.frame, self.stamp, protocol, self.cursor, method, limits)
        result = decision.record()
        if decision.plan:
            handle = f"plan-{len(self.plans) + 1:04d}"
            self.plans[handle] = decision.plan
            result["plan_id"] = handle
        return result

    def current(self, plan):
        if plan.stamp != self.stamp or plan.cursor != self.cursor:
            raise StalePlan(f"Plan revision {plan.stamp.revision}/{plan.cursor} differs from "
                            f"the live world {self.revision}/{self.cursor}")

    @locked
    def validate_plan(self, plan_id):
        plan = self.plans.get(plan_id) if isinstance(plan_id, str) else None
        if plan is None:
            return {"status": "invalid_input", "evidence": {"reason": "Unknown plan handle"}}
        initial = self.version()
        try:
            self.current(plan)
            frame, checked = self.frame, 0
            for route in (*plan.moves, *((plan.forecast,) if plan.forecast else ())):
                if route.samples[0].frame != frame:
                    raise SpatialError("Planned segment does not begin at the current state")
                prior = None
                for sample in route.samples:
                    sample_check = self.scene.check(sample.frame)
                    if sample_check != sample.checked:
                        raise BlockedMotion("Rechecked sample differs from planned FK or clearance", kind="readback")
                    if prior is not None:
                        verify_neighbor(self.scene, prior, sample)
                    prior = sample
                    checked += 1
                frame = route.end
            if not checked:
                self.scene.check(self.frame)
        except (StalePlan, SpatialError, BlockedMotion) as error:
            return {"status": "stale_plan" if isinstance(error, StalePlan) else "preflight_failed",
                    "evidence": {**error_evidence(error), **initial, "world_unchanged": initial == self.version()}}
        return {"status": "valid", "evidence": {**initial, "world_unchanged": True, "checked_samples": checked,
                                                "full_chain_prechecked": plan.forecast is not None}}

    def pre_event(self, sample, protocol):
        mark, current, after = sample.mark, self.frame, sample.frame
        event = asdict(mark)
        if mark.step is not None:
            if mark.step != self.cursor:
                raise SpatialError("Step cursor disagrees with the live protocol")
            step = protocol.steps[self.cursor]
            expected = transition(current, step, self.scene.scenario)
            if (expected.ledger, expected.sample_slots, expected.held) != (after.ledger, after.sample_slots, after.held):
                raise SpatialError("Planned event conflicts with live vessel, grip or liquid state")
        if mark.event in ("aspirate", "dispense"):
            event["tip_local_mm"] = self.scene.confirm_tip(self.live, current)
            event["ledger_before"] = current.ledger.record()
            event["ledger_after"] = after.ledger.record()
        else:
            xyz = object_xyz(self.scene, after, mark.object)
            pose = self.scene.spatial.bench.pose @ Pose(xyz)
            require_pose_match(pose, self.scene.read_position(self.live, mark.object), mark.event)
            if mark.event.endswith("_attached"):
                event["finger_surface_distance_mm"] = self.scene.confirm_grip(self.live, mark.object)
            if mark.event == "module_seated":
                seat = self.scene.spatial.support(current, mark.object, mark.dock)
                if not np.allclose(seat, xyz, rtol=0, atol=1e-8):
                    raise SpatialError("Module disagrees with its permitted destination Dock")
        return event

    def apply_route(self, route, protocol, log, label):
        if route.samples[0].frame != self.frame:
            raise StalePlan("The next trajectory does not begin at the actual applied state")
        previous = route.samples[0]
        for sample in route.samples[1:]:
            if log.interrupt is not None and log.n == log.interrupt:
                log.interrupt = None
                raise Interrupted()
            checked = self.scene.check(sample.frame)
            if checked != sample.checked:
                raise BlockedMotion("Execution recheck changed the planned sample", kind="readback", phase=sample.phase)
            verify_neighbor(self.scene, previous, sample)
            event = self.pre_event(sample, protocol) if sample.mark else None
            self.scene.apply(self.live, sample.frame, checked.q_left, checked.q_right)
            self.frame = sample.frame
            self.revision += 1
            log.applied(self.live, previous, sample, label)
            if event:
                if sample.mark.step is not None:
                    self.active_protocol = protocol.id
                    self.cursor += 1
                if sample.mark.event == "module_seated":
                    log.relocated += 1
                event["readback_world"] = self.scene.read_position(self.live, sample.mark.object).as_dict()
                log.events.append({**event, "applied_sample": log.n, **self.version()})
            previous = sample

    def verified(self, expected, target_seats, protocol):
        check = self.scene.check(self.frame)
        poses = {}
        for name in (*MODULES, *self.scene.bottles):
            measured = self.scene.read_position(self.live, name)
            nominal = self.scene.spatial.bench.pose @ Pose(object_xyz(self.scene, self.frame, name))
            require_pose_match(nominal, measured, name)
            poses[name] = measured.as_dict()
        if (self.frame.ledger != expected.ledger or self.frame.sample_slots != expected.sample_slots
                or self.cursor != len(protocol.steps) or self.frame.seats != target_seats
                or self.frame.held or self.frame.grip or self.frame.tip or self.frame.jaw != OPEN_JAW
                or any(self.frame.tcp(side) != self.scene.homes[side] for side in ("L", "R"))):
            raise SpatialError("Actual final state does not match the protocol postconditions")
        return {"result": "verified_sim", "finished_steps": self.cursor, "ledger": self.frame.ledger.record(),
                "sample_slots": dict(zip(SAMPLES, self.frame.sample_slots, strict=True)),
                "final_seats": self.frame.seats, "object_readback_world": poses,
                "joint_margin_deg": check.joint_margin_deg, "liquid_conserved": True}

    def roll_out(self, plan, log, limits):
        self.current(plan)
        for move in plan.moves:
            seating = next(sample.mark for sample in move.samples if sample.mark and sample.mark.event == "module_seated")
            self.apply_route(move, plan.protocol, log, f"reconstruction:{seating.object}")
        log.layout_completed += 1
        stamp_verdict = "current"
        try:
            self.current(plan)
        except StalePlan:
            stamp_verdict = "stale_plan"
        checkpoint = {"kind": "layout_readback", **self.version(), "seats": self.frame.seats,
                      "previous_plan_revision": plan.stamp.revision, "previous_plan_stale": stamp_verdict == "stale_plan",
                      "previous_plan_validation": stamp_verdict,
                      "module_poses_world": {name: self.scene.read_position(self.live, name).as_dict() for name in MODULES}}
        log.checkpoints.append(checkpoint)
        skill_stamp = self.stamp
        started = perf_counter()
        try:
            route = compile_skill_chain(self.scene, self.frame, plan.protocol, self.cursor, SearchBudget(limits))
        except (SpatialError, BlockedMotion, SearchLimit) as error:
            checkpoint["skill_recompile"] = {"status": "budget_exhausted" if isinstance(error, SearchLimit)
                                              else "preflight_failed", **error_evidence(error),
                                              "world_unchanged": skill_stamp == self.stamp}
            return "skill_preflight_failed", None
        checkpoint["skill_recompile"] = {"status": "valid", "revision": self.revision,
                                          "elapsed_ms": (perf_counter() - started) * 1000,
                                          "targets": route.targets, **route.summary()}
        self.apply_route(route, plan.protocol, log, "protocol")
        return "completed", plan.target_seats

    @locked
    def execute_simulated_plan(self, plan_id, *, capture_trace=False, interrupt_after_samples=None,
                               recovery_attempts=1, limits=Limits()):
        if ((interrupt_after_samples is not None and
             (type(interrupt_after_samples) is not int or interrupt_after_samples < 0))
                or type(recovery_attempts) is not int or recovery_attempts < 0 or not isinstance(limits, Limits)):
            return {"status": "invalid_input", "evidence": {"reason": "Invalid execution options"}}
        before = self.observe_scene()["evidence"]
        valid = self.validate_plan(plan_id)
        if valid["status"] != "valid":
            return valid
        plan = self.plans[plan_id]
        checked = self.scene.check(self.frame)
        log = RunLog(self.live, Sample("start", self.frame, checked), capture_trace, interrupt_after_samples)
        expected = inventory_feasible(self.scene, self.frame, plan.protocol, self.cursor)
        status, proof = "interrupted", None
        for attempt in range(recovery_attempts + 1):
            try:
                status, seats = self.roll_out(plan, log, limits)
                if status == "completed":
                    proof = self.verified(expected, seats, plan.protocol)
                break
            except (Interrupted, SpatialError, BlockedMotion) as error:
                status = "interrupted"
                interruption = {"attempt": attempt + 1, **error_evidence(error),
                                "actual": self.observe_scene()["evidence"], "applied_sample": log.n}
                log.recoveries.append(interruption)
                if attempt == recovery_attempts:
                    break
                decision = search(self.scene, self.frame, self.stamp, plan.protocol, self.cursor, "joint", limits)
                interruption["replan"] = decision.record()
                if decision.plan is None:
                    break
                plan = decision.plan
        after = self.observe_scene()["evidence"]
        if proof:
            self.active_protocol, self.cursor = None, 0
        result = {"status": status, "run_id": f"run-{len(self.runs) + 1:04d}", "evidence": {
            "start": before, "end": after, "events": log.events, "checkpoints": log.checkpoints,
            "recovery": log.recoveries, "execution_metrics": log.metrics(), "verification": proof,
            "liquid_conserved": before["ledger"]["total_ul"] == after["ledger"]["total_ul"],
        }}
        if capture_trace:
            result["trace"] = {"schema_version": 1, "scenario": self.scene.scenario.as_dict(), "samples": log.rows}
        self.runs[result["run_id"]] = result
        return result

    @locked
    def verify_result(self, run_id):
        run = self.runs.get(run_id) if isinstance(run_id, str) else None
        if run is None:
            return {"status": "invalid_input", "evidence": {"reason": "Unknown run handle"}}
        evidence = run["evidence"]
        return {"status": "verified_sim" if evidence["verification"] else "unverified",
                "evidence": {"postconditions": evidence["verification"], "run_status": run["status"],
                             "liquid_conserved": evidence["liquid_conserved"],
                             "end_revision": evidence["end"]["revision"], "scope": "saved simulator readback for this run"}}
