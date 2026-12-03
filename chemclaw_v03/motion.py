"""Sampled MuJoCo skills. Preflight and execution own separate MjData instances."""

from dataclasses import dataclass, replace
from hashlib import sha256
import json
from math import atan2, ceil, cos, pi, sin, sqrt

import mujoco
import numpy as np

from .scene import Workcell


OPEN_JAW_M = 0.025
MAX_TCP_STEP_M = 0.005
MAX_JOINT_STEP_RAD = np.deg2rad(12)
PENETRATION_M = 0.0001
POSE_ERROR_M = 0.00001
POSE_ANGLE_ERROR_RAD = 0.00003
UP = np.array((0.0, 0.0, 1.0))
R_ANCHOR = "right_rotary_spindle"
L_ANCHOR = "L_flange_body"


class MotionRejected(RuntimeError):
    def __init__(self, reason, details=None):
        super().__init__(reason)
        self.reason = reason
        self.details = details or {}


class MotionInterrupted(MotionRejected):
    """An interruption occurred after applying the recorded checkpoint."""


def quat_product(left, right):
    result = np.empty(4)
    mujoco.mju_mulQuat(result, np.asarray(left, dtype=float), np.asarray(right, dtype=float))
    return result


def quat_inverse(quat):
    return np.asarray(quat, dtype=float) * (1.0, -1.0, -1.0, -1.0)


def rotate(quat, point):
    result = np.empty(3)
    mujoco.mju_rotVecQuat(result, np.asarray(point, dtype=float), np.asarray(quat, dtype=float))
    return result


def axial_quat(angle):
    return np.array((cos(angle / 2), 0.0, 0.0, sin(angle / 2)))


def wrap(angle):
    return (angle + pi) % (2 * pi) - pi


def yaw_between(start, end):
    delta = quat_product(end, quat_inverse(start))
    return wrap(2 * atan2(delta[3], delta[0]))


def frames_equal(first, second):
    for name in ("qpos", "mocap_pos", "mocap_quat"):
        left, right = np.asarray(first[name]), np.asarray(second[name])
        if left.shape != right.shape or not np.allclose(left, right, rtol=0.0, atol=1e-9):
            return False
    return True


def matches_independent_preflight(actual, planned):
    """Bind a readback to the exact frame submitted to the independent auditor."""
    return (all(np.array_equal(actual[name], planned[name]) for name in ("qpos", "mocap_pos", "mocap_quat"))
            and all(actual.get(name) == planned.get(name) for name in
                    ("phase", "t_s", "attachments", "contacts", "liquid_volume_uL", "mark", "tcp_targets",
                     "body_readback_sha256")))


def frame_checkpoint(frame):
    data = {name: frame[name] for name in ("qpos", "mocap_pos", "mocap_quat")}
    return {**{name: np.asarray(value).tolist() for name, value in data.items()},
            **{name: frame[name] for name in ("attachments", "contacts", "phase", "t_s", "liquid_volume_uL")}}


def load_frame(model, data, frame):
    data.qpos[:] = frame["qpos"]
    data.mocap_pos[:] = frame["mocap_pos"]
    data.mocap_quat[:] = frame["mocap_quat"]
    data.time = frame["t_s"]
    mujoco.mj_fwdPosition(model, data)


def trace_fingerprint(frames):
    digest = sha256()
    coordinates = ("qpos", "mocap_pos", "mocap_quat")
    for frame in frames:
        for key in coordinates:
            digest.update(np.asarray(frame[key], dtype="<f8").tobytes())
        metadata = {key: val for key, val in frame.items() if key not in coordinates}
        digest.update(json.dumps(metadata, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8"))
    return digest.hexdigest()


@dataclass(frozen=True)
class MotionPlan:
    step: dict
    frames: tuple
    audit: dict
    targets: dict
    changed_objects: tuple

    @property
    def checkpoint(self):
        return frame_checkpoint(self.frames[-1])


class MotionBackend:
    def __init__(self, layout_id):
        from .audit import TrajectoryAuditor
        from .recording import scene_digest

        self.scene = Workcell(layout_id)
        self.auditor = TrajectoryAuditor(self.scene)
        self.scene_sha256 = scene_digest(self.scene)
        self.ik_cache = {}
        self.payload_pairs = {}
        self.mocap_bodies = np.flatnonzero(self.scene.model.body_mocapid >= 0)
        self.mocap_bodies = self.mocap_bodies[np.argsort(self.scene.model.body_mocapid[self.mocap_bodies])]
        self.last_applied = None

    def solve(self, arm, xyz, yaw_offset=0.0):
        key = arm, tuple(round(float(value), 10) for value in xyz), yaw_offset
        if key not in self.ik_cache:
            if len(self.ik_cache) >= 16000:
                self.ik_cache.clear()
            try:
                target = np.asarray(key[1])
                if yaw_offset:
                    # The cylindrical nozzle allows axial orientation freedom.
                    # The frozen FR3 solver takes yaw as its orientation input.
                    cell = self.scene.cell
                    position = cell.world_to_base[arm] @ (target - cell.bases[arm])
                    yaw = cell.tool_yaw[arm] - cell.base_yaw[arm] + yaw_offset
                    solved = cell.fr3.solve_tool_down(position, yaw, cell.tool_lengths[arm], cell.mirrored[arm])
                else:
                    solved = self.scene.solve(arm, target)
                self.ik_cache[key] = solved
            except ValueError as error:
                self.ik_cache[key] = str(error)
        result = self.ik_cache[key]
        if isinstance(result, str):
            raise MotionRejected("tool-down inverse kinematics failed", {"arm": arm, "target_m": key[1],
                                 "error": result, "kind": "ik"})
        return result

    def axial_left(self, xyz, previous_wrist):
        error = None
        for offset in (0.0, pi / 2, -pi / 2, pi):
            try:
                q = self.solve("L", xyz, yaw_offset=offset).copy()
            except MotionRejected as invalid:
                error = invalid
                continue
            nominal = q[5] + offset
            continuous = previous_wrist + wrap(nominal - previous_wrist)
            lower, upper = self.scene.ranges["L"]
            q[5] = np.clip(continuous, lower[5] + np.deg2rad(3), upper[5] - np.deg2rad(3))
            return q
        raise error

    def generate(self, step, before, after):
        """Generate a continuous candidate whose independent audit is still pending."""
        try:
            builder = SkillBuilder(self, before, after)
        except (KeyError, ValueError) as error:
            raise MotionRejected("physical start state could not be resolved", {
                "kind": "unknown_physical_start", "step_id": step["id"], "detail": str(error)}) from error
        try:
            builder.prepare(step)
        except MotionRejected as error:
            error.details.setdefault("phase", builder.frames[-1]["phase"])
            error.details.setdefault("preview_samples", len(builder.frames))
            error.details.setdefault("step_id", step["id"])
            raise
        return MotionPlan(dict(step), tuple(builder.frames), {}, builder.targets, tuple(sorted(builder.changed)))

    def validate(self, plan):
        audit = self.auditor.evaluate(plan.frames)
        if audit["status"] != "passed":
            raise MotionRejected("independent trajectory preflight rejected the skill",
                                 {"audit": audit, "step_id": plan.step["id"], "kind": "independent_audit"})
        return replace(plan, audit=dict(audit, dense_preflight_sha256=trace_fingerprint(plan.frames)))

    def preflight(self, step, before, after):
        return self.validate(self.generate(step, before, after))

    def checkpoint(self, plan):
        return plan.checkpoint

    def readback_digest(self, data):
        """Exact FK witness, independent of quaternion normalization in mocap arrays."""
        digest = sha256(data.xpos[self.mocap_bodies].astype("<f8", copy=False).tobytes())
        digest.update(data.xquat[self.mocap_bodies].astype("<f8", copy=False).tobytes())
        digest.update(data.site_xpos.astype("<f8", copy=False).tobytes())
        return digest.hexdigest()

    def execute(self, plan, on_frame=None, *, resume=None):
        if plan.audit.get("status") != "passed":
            raise MotionRejected("motion candidate has no accepted independent trajectory audit")
        if trace_fingerprint(plan.frames) != plan.audit.get("dense_preflight_sha256"):
            raise MotionRejected("trajectory changed after independent preflight")
        model = self.scene.model
        latest = plan.frames[0]
        start_index = 0
        if resume is not None:
            start_index = resume["index"]
            if (resume.get("step_id") != plan.step["id"] or not 0 <= start_index < len(plan.frames)
                    or not frames_equal(plan.frames[start_index], resume["checkpoint"])):
                raise MotionRejected("interrupted checkpoint does not match this validated skill")
            latest = plan.frames[start_index]
        if self.last_applied is not None and not frames_equal(latest, self.last_applied):
            raise MotionRejected("validated skill starts at a stale MuJoCo checkpoint", {"kind": "stale_motion"})

        live = mujoco.MjData(model)
        applied = [] if resume is None else list(resume.get("applied_prefix", ()))
        if resume is not None and (len(applied) != start_index + 1 or not all(
                matches_independent_preflight(observed, expected) for expected, observed in zip(plan.frames, applied))):
            raise MotionRejected("resume requires the applied prefix with its original contact and liquid evidence")
        if applied:
            load_frame(model, live, applied[-1])
            start_index += 1
        for index, frame in enumerate(plan.frames[start_index:], start=start_index):
            load_frame(model, live, frame)
            actual = dict(frame, qpos=live.qpos.tolist(), mocap_pos=live.mocap_pos.tolist(),
                          mocap_quat=live.mocap_quat.tolist(), body_readback_sha256=self.readback_digest(live),
                          tcp_readback={side: self.scene.tcp(live, side).tolist() for side in self.scene.arm_qpos})
            applied.append(actual)
            if on_frame is not None:
                try:
                    on_frame(live, actual)
                except Exception as error:
                    self.last_applied = frame_checkpoint(actual)
                    raise MotionInterrupted("skill interrupted after a verified sample", {
                        "index": index, "step_id": plan.step["id"], "checkpoint": self.last_applied,
                        "phase": actual["phase"], "applied_prefix": applied,
                        "applied_mark": next((sample["mark"] for sample in
                            reversed(applied) if "mark" in sample), None)}) from error

        self.last_applied = frame_checkpoint(applied[-1])
        if (len(applied) == len(plan.frames) and all(matches_independent_preflight(actual, planned)
                                                    for actual, planned in zip(applied, plan.frames))):
            audit = dict(plan.audit, applied_proof="applied_identity_matches_dense_preflight")
        else:
            audit = dict(self.auditor.evaluate(tuple(applied)), applied_proof="independent_dense_applied_recheck")
        if audit["status"] != "passed":
            raise MotionRejected("independent applied trajectory audit rejected the skill",
                                 {"kind": "applied_audit", "audit": audit, "checkpoint": self.last_applied})
        poses = {}
        for entity in plan.changed_objects:
            body = live.body(entity)
            poses[entity] = {"position_m": body.xpos.tolist(), "quat_wxyz": body.xquat.tolist(),
                             "frame": "world", "evidence": "verified_sim"}
        for entity, target in plan.targets.items():
            position = np.asarray(poses[entity]["position_m"])
            quat = np.asarray(poses[entity]["quat_wxyz"])
            if np.linalg.norm(position - target[0]) > POSE_ERROR_M or (
                    2 * np.arccos(np.clip(abs(quat @ target[1]), 0.0, 1.0)) > POSE_ANGLE_ERROR_RAD):
                raise MotionRejected("applied object did not reach its verified support pose",
                                     {"entity_id": entity, "readback": poses[entity],
                                      "checkpoint": self.last_applied})
        return {"duration_s": applied[-1]["t_s"], "checkpoint": self.last_applied,
                "audit": audit, "pose_readback": poses,
                "trajectory": {"schema": "chemclaw.campaign.trajectory.v2", "step_id": plan.step["id"],
                               "layout_id": self.scene.layout_id, "scene_sha256": self.scene_sha256,
                               "preflight": plan.audit, "frames": applied}}


class SkillBuilder:
    def __init__(self, backend, before, after):
        self.backend, self.scene = backend, backend.scene
        self.before, self.after = before, after
        self.model = self.scene.model
        self.data = self.scene.new_data(before)
        self.frames = []
        self.targets, self.changed = {}, set()
        self.left_axial_freedom = False
        self.attachments = {}
        self.contacts = {
            "docks": {entity: module["location"]["dock_id"] for entity, module in before["modules"].items()
                      if module["location"]["kind"] == "dock"},
            "slots": {entity: vial["location"] for entity, vial in before["vials"].items()
                      if vial["location"]["kind"] in ("slot", "station")},
            "closed_caps": {entity: cap["location"]["vial_id"] for entity, cap in before["caps"].items()
                            if cap["location"]["kind"] == "vial"},
            "cap_slots": {entity: cap["location"] for entity, cap in before["caps"].items()
                          if cap["location"]["kind"] == "station"},
            "tip_slots": {entity: tip["location"] for entity, tip in before["tips"].items()
                          if tip["location"]["kind"] == "station"},
        }
        self.liquids = {entity: vial["liquid"]["volume_uL"] for entity, vial in before["vials"].items()}
        mujoco.mj_fwdPosition(self.model, self.data)
        for vial, slot in self.contacts["slots"].items():
            if slot["kind"] == "slot":
                self.attach(vial, slot["module_id"])
        for lid, vial in self.contacts["closed_caps"].items():
            self.attach(lid, vial)
        tip = before["device"].get("tip_id")
        if tip is not None:
            point, orientation = self.current_pose(tip)
            if np.linalg.norm(point - self.tcp("L")) > POSE_ERROR_M or rotate(orientation, UP)[2] < .99999:
                raise MotionRejected("mounted tip in checkpoint does not match left-tool readback", {
                    "kind": "unknown_physical_start", "tip_id": tip})
            self.attach(tip, L_ANCHOR)
        self.capture("start")

    def current_pose(self, entity):
        body = self.data.body(entity)
        return body.xpos.copy(), body.xquat.copy()

    def tcp(self, side):
        return self.data.site(f"{side}_tool").xpos.copy()

    def attach(self, child, parent):
        pos, quat = self.current_pose(child)
        parent_pos, parent_quat = self.current_pose(parent)
        inverse = quat_inverse(parent_quat)
        self.attachments[child] = {"anchor_body": parent,
                                   "relative_pos": rotate(inverse, pos - parent_pos).tolist(),
                                   "relative_quat": quat_product(inverse, quat).tolist()}

    def anchor_motion(self):
        """Resolve moving attachment chains from actual flange FK."""
        roots = {L_ANCHOR, R_ANCHOR}
        dynamic = set(roots)
        ordered = []
        while True:
            layer = [name for name, link in self.attachments.items()
                     if name not in dynamic and link["anchor_body"] in dynamic]
            if not layer:
                break
            ordered.extend(layer)
            dynamic.update(layer)
        if ordered:
            mujoco.mj_kinematics(self.model, self.data)
            for name in ordered:
                link = self.attachments[name]
                anchor = link["anchor_body"]
                if anchor in self.scene.mocaps:
                    index = self.scene.mocaps[anchor]
                    position, orientation = self.data.mocap_pos[index], self.data.mocap_quat[index]
                else:
                    position, orientation = self.current_pose(anchor)
                index = self.scene.mocaps[name]
                self.data.mocap_pos[index] = position + rotate(orientation, link["relative_pos"])
                self.data.mocap_quat[index] = quat_product(orientation, link["relative_quat"])
        mujoco.mj_fwdPosition(self.model, self.data)

    def set_context(self, collection, entity, value=None):
        mapping = self.contacts[collection].copy()
        if value is None:
            mapping.pop(entity, None)
        else:
            mapping[entity] = value
        self.contacts[collection] = mapping

    def capture(self, phase, *, duration=0.0, side=None, target=None, mark=None):
        frame = {"phase": phase, "t_s": duration + (self.frames[-1]["t_s"] if self.frames else 0.0),
                 "qpos": self.data.qpos.copy(), "mocap_pos": self.data.mocap_pos.copy(),
                 "mocap_quat": self.data.mocap_quat.copy(), "attachments": self.attachments.copy(),
                 "contacts": self.contacts.copy(), "liquid_volume_uL": self.liquids,
                 "body_readback_sha256": self.backend.readback_digest(self.data)}
        if side is not None:
            frame["tcp_targets"] = {side: np.asarray(target).tolist()}
            if side == "L" and self.left_axial_freedom:
                frame["tool_yaw_mode"] = "pipette_axial"
        if mark is not None:
            frame["mark"] = mark
        self.frames.append(frame)

    def restore(self, index):
        frame = self.frames[index]
        self.frames[index + 1:] = []
        self.data.qpos[:] = frame["qpos"]
        self.data.mocap_pos[:] = frame["mocap_pos"]
        self.data.mocap_quat[:] = frame["mocap_quat"]
        self.contacts = frame["contacts"].copy()
        self.attachments = frame["attachments"].copy()
        mujoco.mj_fwdPosition(self.model, self.data)

    def route_collision(self, side):
        """Early reject large collisions in free arm transit; final checks are independent."""
        prefix = f"{side}_"
        arm_bodies = self.scene.arm_body_ids[side] if hasattr(self.scene, "arm_body_ids") else None
        moving_anchor = R_ANCHOR if side == "R" else L_ANCHOR

        def carried(entity):
            while link := self.attachments.get(entity):
                entity = link["anchor_body"]
            return entity == moving_anchor

        for contact in self.data.contact:
            if contact.dist >= -PENETRATION_M:
                continue
            geoms = [int(geom) for geom in (contact.geom1, contact.geom2)]
            bodies = [int(self.model.geom_bodyid[geom]) for geom in geoms]
            names = [self.model.body(index).name for index in bodies]
            is_arm = [index in arm_bodies if arm_bodies is not None else
                      name.startswith(prefix) or (side == "R" and name.startswith(("right_rotary", "rotary_finger")))
                      for index, name in zip(bodies, names)]
            is_payload = [carried(name) for name in names]
            if not any(is_arm) and not any(is_payload):
                continue
            if all(is_payload) and any(self.contacts["closed_caps"].get(a) == b
                                       for a, b in (names, names[::-1])):
                continue
            if any(self.contacts["slots"].get(a, {}).get("module_id") == b
                   for a, b in (names, names[::-1])):
                continue
            pair = [self.scene.collision_class[geom] for geom in geoms]
            expected = False
            grasp = self.contacts.get("grasp", {})
            for first, second in ((0, 1), (1, 0)):
                proximal, distal = pair[first], pair[second]
                if (proximal["kind"] == "arm" and proximal["owner"] == "R" and proximal["part"] == "finger"
                        and distal["owner"] == grasp.get("entity_id") and distal["part"] == grasp.get("affordance")):
                    expected |= self.pinch_gap(geoms[second], geoms[first]) >= -PENETRATION_M
                if (proximal["kind"] == "arm" and proximal["owner"] == "L" and proximal["part"] == "nozzle"
                        and distal["kind"] == "tip" and distal["part"] in ("hub", "shaft")):
                    expected |= (self.attachments.get(distal["owner"], {}).get("anchor_body") == L_ANCHOR
                                 or self.contacts.get("tip_socket") == distal["owner"])
            if expected:
                continue
            raise MotionRejected("MuJoCo detected penetration during route sampling", {
                "kind": "contact", "phase": self.frames[-1]["phase"], "bodies": names,
                "geoms": [self.model.geom(geom).name for geom in geoms], "distance_m": float(contact.dist)})
        if side == "R":
            self.screen_right_arm_payload(tuple(sorted(entity for entity in self.attachments if carried(entity))))

    def screen_right_arm_payload(self, entities):
        """Explicit narrow phase includes attached payload pairs missing from native contacts."""
        if not entities:
            return
        metadata = self.scene.collision_class
        cache = self.backend.payload_pairs
        if entities not in cache:
            arm = [index for index, geom in metadata.items() if geom["kind"] == "arm" and geom["owner"] == "R"]
            load = [index for index, geom in metadata.items() if geom["owner"] in entities]
            cache[entities] = np.repeat(arm, len(load)), np.tile(load, len(arm))
        arm, payload = cache[entities]
        rotation = self.data.geom_xmat.reshape(-1, 3, 3)
        envelope = self.model.geom_aabb
        centers = self.data.geom_xpos + (rotation @ envelope[:, :3, None])[:, :, 0]
        half = (np.abs(rotation) @ envelope[:, 3:, None])[:, :, 0]
        broad = np.all(np.abs(centers[arm] - centers[payload]) <= half[arm] + half[payload] + PENETRATION_M, axis=1)
        grasp = self.contacts.get("grasp", {})
        for arm_geom, object_geom in zip(arm[broad], payload[broad], strict=True):
            first, second = metadata[arm_geom], metadata[object_geom]
            if (first["part"] == "finger" and second["owner"] == grasp.get("entity_id")
                    and second["part"] == grasp.get("affordance")):
                gap = self.pinch_gap(object_geom, arm_geom)
            else:
                gap = float(mujoco.mj_geomDistance(self.model, self.data, arm_geom, object_geom, .003, None))
            if gap < -PENETRATION_M:
                raise MotionRejected("the carried payload crosses the right arm envelope", {
                    "kind": "payload_arm_contact", "phase": self.frames[-1]["phase"],
                    "geoms": [self.model.geom(arm_geom).name, self.model.geom(object_geom).name],
                    "distance_m": gap})

    def linear(self, side, goal, phase, *, spin=None, thread=None, screen=False):
        start = self.tcp(side)
        goal = np.asarray(goal)
        prev_spin = float(self.data.qpos[self.scene.spin_qpos])
        end_spin = prev_spin if spin is None else spin
        length = float(np.linalg.norm(goal - start))
        turn = abs(end_spin - prev_spin)
        points = max(1, ceil(length / (MAX_TCP_STEP_M * .999)), ceil(turn / np.deg2rad(6)))
        for i in range(1, points + 1):
            ratio = i / points
            target = start + ratio * (goal - start)
            joint_ids = self.scene.arm_qpos[side]
            if side == "L" and self.left_axial_freedom:
                q = self.backend.axial_left(target, self.data.qpos[joint_ids[5]])
            else:
                q = self.backend.solve(side, target)
            if np.max(np.abs(q - self.data.qpos[joint_ids])) > MAX_JOINT_STEP_RAD:
                raise MotionRejected("adjacent arm samples exceed the frozen joint delta", {
                    "arm": side, "target_m": target.tolist(), "phase": phase, "kind": "continuity"})
            self.data.qpos[joint_ids] = q
            self.data.qpos[self.scene.spin_qpos] = prev_spin + ratio * (end_spin - prev_spin)
            self.anchor_motion()
            tool = self.data.site(f"{side}_tool")
            if np.linalg.norm(tool.xpos - target) > POSE_ERROR_M or tool.xmat.reshape(3, 3)[2, 2] > -.99999:
                raise MotionRejected("MuJoCo FK did not reach the commanded TCP", {
                    "arm": side, "target_m": target.tolist(), "phase": phase, "kind": "fk"})
            if thread is not None:
                vial, cap, turn_rad = thread
                self.thread_context(vial, cap, turn_rad(ratio))
            if screen:
                self.route_collision(side)
            self.capture(phase, duration=max(length / .15, turn / 4.0) / points, side=side, target=target)

    def transit(self, side, goal, phase, *, carrying=False):
        start = self.tcp(side)
        goal = np.asarray(goal)
        if np.linalg.norm(start - goal) < 1e-9:
            return
        minimum = float(max(start[2], goal[2], .105 if carrying else .085))
        # Carried objects are already lifted clear of their supports by the caller.
        # Test the shortest connection before adding vertical headroom at both ends.
        options = [(goal,)]
        levels = tuple(dict.fromkeys(max(minimum, z) for z in (.145, .190, .235, .280)))
        for height in levels:
            options.append((np.array((*start[:2], height)), np.array((*goal[:2], height)), goal))
        xy = goal[:2] - start[:2]
        span = np.linalg.norm(xy)
        if span > .020:
            normal = np.array((-xy[1], xy[0])) / span
            midpoint = (goal[:2] + start[:2]) / 2
            for offset in (.080, -.080, .150, -.150):
                waypoint_xy = midpoint + offset * normal
                options.append((np.array((*waypoint_xy, minimum)), goal))
                for height in levels[:2]:
                    options.append((np.array((*start[:2], height)), np.array((*waypoint_xy, height)),
                                    np.array((*goal[:2], height)), goal))
        checkpoint = len(self.frames) - 1
        saved_context = self.contacts.copy()
        failures = []
        settings = (False, True) if side == "L" and not self.left_axial_freedom else (self.left_axial_freedom,)
        for free_left in settings:
            self.left_axial_freedom = free_left
            for path in options:
                try:
                    for point in path:
                        if np.linalg.norm(self.tcp(side) - point) > 1e-9:
                            self.linear(side, point, phase, screen=True)
                    return
                except MotionRejected as error:
                    failures.append(error)
                    self.restore(checkpoint)
                    self.contacts = saved_context.copy()
        raise MotionRejected("no checked direct, raised or bounded-detour route reached the target", {
            "kind": "route_search", "phase": phase, "failures": [error.details for error in failures],
            "target_m": goal.tolist(), "arm": side}) from failures[-1]

    def jaw(self, label, index, value):
        fingers = self.scene.jaw_qpos[index]
        current = float(self.data.qpos[fingers[0]])
        if not 0 <= value <= OPEN_JAW_M:
            raise MotionRejected("required jaw opening is outside the nominal stroke", {"jaw": index, "qpos_m": value})
        increments = max(1, ceil(abs(value - current) / .001))
        for opening in np.linspace(current, value, increments + 1)[1:]:
            self.data.qpos[fingers] = opening
            self.anchor_motion()
            self.capture(label, duration=abs(value - current) / .075 / increments)

    def specs(self, vial):
        return self.scene.vial_spec[self.before["vials"][vial]["spec_id"]]

    def grip(self, entity, affordance, jaw_radius, phase):
        self.contacts["grasp"] = {"arm": "R", "entity_id": entity, "affordance": affordance}
        self.jaw(phase, "rotary", jaw_radius - .0038)
        gaps = self.confirm_pinch(entity, affordance, "R")
        self.capture(f"{phase}_closed", mark={"kind": "pinch", "entity_id": entity,
                     "affordance": affordance, "gap_mm": gaps})

    def confirm_pinch(self, entity, affordance, gripper):
        collider = self.scene.collision_class
        grasp_geoms = [index for index, meta in collider.items()
                       if meta["owner"] == entity and meta["part"] == affordance]
        fingers = [index for index, meta in collider.items()
                   if meta["owner"] == gripper and meta["part"] == "finger"]
        if len(grasp_geoms) != 1 or len(fingers) != 2:
            raise MotionRejected("grasp geometry is missing bilateral contact surfaces", {
                "entity_id": entity, "affordance": affordance, "gripper": gripper,
                "grasp_geoms": grasp_geoms, "fingers": fingers})
        target = grasp_geoms[0]
        gaps = [self.pinch_gap(target, finger) for finger in fingers]
        if max(map(abs, gaps)) > PENETRATION_M:
            raise MotionRejected("both jaws did not verify the named grasp surface", {
                "entity_id": entity, "gripper": gripper, "affordance": affordance,
                "gap_mm": [gap * 1000 for gap in gaps], "kind": "bilateral_grasp"})
        return [gap * 1000 for gap in gaps]

    def pinch_gap(self, target, finger):
        # On centered, tangent cylinder/box faces the generic convex solver can
        # return the full width as penetration. The pinch model uses the actual
        # translated jaw face and cylindrical rolling envelope.
        finger_axes = self.data.geom_xmat[finger].reshape(3, 3)
        target_axes = self.data.geom_xmat[target].reshape(3, 3)
        delta = finger_axes.T @ (self.data.geom_xpos[target] - self.data.geom_xpos[finger])
        if (self.model.geom_type[target] == mujoco.mjtGeom.mjGEOM_CYLINDER
                and abs((finger_axes.T @ target_axes)[2, 2]) > .99999):
            depth = np.abs(delta) - self.model.geom_size[finger]
            radial = float(np.linalg.norm(np.maximum(depth[:2], 0))) + min(float(max(depth[:2])), 0.0)
            radius, half_height = self.model.geom_size[target][:2]
            return max(radial - radius, depth[2] - half_height)
        if self.model.geom_type[target] == mujoco.mjtGeom.mjGEOM_BOX:
            orientation = np.abs(finger_axes.T @ target_axes)
            if np.allclose(orientation.max(axis=0), 1.0, rtol=0.0, atol=1e-8):
                delta = np.abs(delta) - self.model.geom_size[finger] - orientation @ self.model.geom_size[target]
                return float(max(delta))
        return float(mujoco.mj_geomDistance(self.model, self.data, target, finger, .02, None))

    def release(self, phase):
        self.jaw(phase, "rotary", OPEN_JAW_M)

    def seat_check(self, entity, position, quat):
        actual, actual_quat = self.current_pose(entity)
        gap = float(np.linalg.norm(actual - position))
        angle = 2 * np.arccos(np.clip(abs(actual_quat @ quat), 0.0, 1.0))
        if gap > POSE_ERROR_M or angle > POSE_ANGLE_ERROR_RAD:
            raise MotionRejected("object handoff would change its pose discontinuously", {"entity_id": entity,
                                 "position_error_m": gap, "rotation_error_rad": float(angle)})

    def body_shift(self, side, entity, position):
        actual, _ = self.current_pose(entity)
        return self.tcp(side) + np.asarray(position) - actual

    def orient_held(self, entity, goal_quat, phase):
        _, actual_quat = self.current_pose(entity)
        angle = yaw_between(actual_quat, goal_quat)
        if abs(angle) > 1e-8:
            self.linear("R", self.tcp("R"), phase, spin=float(self.data.qpos[self.scene.spin_qpos]) - angle)

    def lift_to(self, arm, height, phase):
        start = self.tcp(arm)
        self.linear(arm, start + height * UP, phase)

    def vial_hover(self, point, nominal):
        """Find a vertical clearance on the same IK branch at an edge pocket."""
        for height in (nominal, .050, .040, .030, .024):
            if height > nominal:
                continue
            hover = point + height * UP
            try:
                self.backend.solve("R", hover)
            except MotionRejected:
                continue
            return hover
        raise MotionRejected("vial support has no reachable 24 mm approach clearance", {
            "kind": "ik", "target_m": np.asarray(point).tolist()})

    def home(self, arm):
        self.transit(arm, self.scene.homes[arm], f"{arm}_home")
        if arm == "L" and self.left_axial_freedom:
            wrist = self.scene.arm_qpos["L"][5]
            start = float(self.data.qpos[wrist])
            goal = float(self.backend.solve("L", self.scene.homes["L"])[5])
            count = max(1, ceil(abs(start - goal) / np.deg2rad(6)))
            for angle in np.linspace(start, goal, count + 1)[1:]:
                self.data.qpos[wrist] = angle
                self.anchor_motion()
                self.route_collision("L")
                self.capture("L_home_axial_alignment", duration=abs(start - goal) / count / 2.5,
                             side="L", target=self.scene.homes["L"])
            self.left_axial_freedom = False

    def vial_pick_target(self, vial, cap=None):
        spec = self.specs(vial)
        if cap:
            point, _ = self.current_pose(cap)
            height = spec["cap_grasp_z_m"] - spec["cap_center_mm"] * .001
            return point + height * UP, cap, "shell", spec["cap_diameter_mm"] * .0005
        point, _ = self.current_pose(vial)
        height = spec["vial_grasp_z_m"]
        if height >= spec["shoulder_mm"] * .001:
            return point + height * UP, vial, "neck", spec["mouth_diameter_mm"] * .0005
        return point + height * UP, vial, "body", spec["body_diameter_mm"] * .0005

    def move_vial(self, vial, destination, pose, *, cap=None, allow_open=False):
        position, orientation = pose
        start, _ = self.current_pose(vial)
        if not cap and self.liquids[vial] and (not allow_open or np.linalg.norm(position - start) > .45):
            raise MotionRejected("loaded open vial requires an explicitly allowed short upright route", {
                "vial_id": vial, "straight_distance_m": float(np.linalg.norm(position - start)),
                "open_travel_limit_m": .45, "kind": "open_vial_interlock"})
        target, gripped, affordance, radius = self.vial_pick_target(vial, cap)
        pick_hover = self.vial_hover(target, .060)
        self.transit("R", pick_hover, "vial_pick_approach")
        self.contacts["grasp"] = {"arm": "R", "entity_id": gripped, "affordance": affordance}
        self.linear("R", target, "vial_pick_align")
        self.grip(gripped, affordance, radius, "vial_pick")
        self.attach(vial, R_ANCHOR)
        self.capture("vial_lift", mark={"kind": "lift", "entity_id": vial})
        self.linear("R", pick_hover, "vial_lift")
        self.set_context("slots", vial)
        self.orient_held(vial, orientation, "vial_transport_align")
        at_seat = self.body_shift("R", vial, position)
        self.transit("R", self.vial_hover(at_seat, .058), "vial_transit", carrying=True)
        self.set_context("slots", vial, destination)
        self.linear("R", at_seat, "vial_place")
        self.seat_check(vial, position, orientation)
        del self.attachments[vial]
        if destination["kind"] == "slot":
            self.attach(vial, destination["module_id"])
        self.capture("vial_place", mark={"kind": "seat", "entity_id": vial, "location": destination})
        self.release("vial_place_release")
        self.linear("R", self.vial_hover(at_seat, .047), "vial_place_retract")
        self.contacts.pop("grasp", None)
        self.changed.add(vial)
        if cap:
            self.changed.add(cap)

    def clamp(self, vial, *, close):
        if close:
            self.contacts["clamp_vial"] = vial
        width_m = self.specs(vial)["body_diameter_mm"] * .0005
        slide = width_m - self.scene.clamp_inner_face_m if close else OPEN_JAW_M
        self.jaw("clamp_close" if close else "clamp_open", "parallel", slide)
        gaps = self.confirm_pinch(vial, "body", "clamp") if close else None
        if not close:
            self.contacts.pop("clamp_vial", None)
        self.capture("clamp_close" if close else "clamp_open",
                     mark={"kind": "clamp_engaged" if close else "clamp_released",
                           "entity_id": vial, "gap_mm": gaps})

    def rotate_thread(self, vial, cap, *, opening):
        spec = self.specs(vial)
        turn = spec["thread_turn_rad"]
        lift = spec["thread_lift_m"]
        total = self.thread_clearance(vial)
        tool = self.tcp("R")
        spin = float(self.data.qpos[self.scene.spin_qpos])
        if opening:
            self.thread_context(vial, cap, 0.0)
            self.capture("cap_unscrew")
            self.linear("R", tool + lift * UP, "cap_unscrew", spin=spin - turn,
                        thread=(vial, cap, lambda ratio: turn * ratio))
            self.linear("R", tool + total * UP, "cap_extraction", thread=(vial, cap, lambda ratio: turn))
            self.contacts.pop("thread", None)
        else:
            self.thread_context(vial, cap, turn)
            self.capture("cap_thread_entry")
            self.linear("R", tool - (total - lift) * UP, "cap_thread_entry", thread=(vial, cap, lambda ratio: turn))
            self.linear("R", tool - total * UP, "cap_screw", spin=spin + turn,
                        thread=(vial, cap, lambda ratio: turn * (1 - ratio)))

    def thread_context(self, vial, cap, turn):
        vial_position, vial_quat = self.current_pose(vial)
        cap_position, cap_quat = self.current_pose(cap)
        height = self.specs(vial)["cap_center_mm"] * .001
        self.contacts["thread"] = {"vial_id": vial, "cap_id": cap,
                                   "lift_m": float(cap_position[2] - vial_position[2] - height),
                                   "turn_rad": float(turn),
                                   "observed_wrapped_turn_rad": yaw_between(vial_quat, cap_quat)}

    def thread_clearance(self, vial):
        spec = self.specs(vial)
        cap_lower = spec["capped_height_mm"] - spec["cap_height_mm"]
        return max(spec["thread_lift_m"], (spec["glass_height_mm"] - cap_lower) * .001) + .003

    def at_clamp(self, vial, cap, *, opening, allow_open):
        clamp = {"kind": "station", "station_id": "clamp", "slot_id": "1"}
        self.move_vial(vial, clamp, self.scene.station_pose("clamp", "1"), cap=cap if opening else None,
                       allow_open=allow_open)
        self.clamp(vial, close=True)

    def pick_cap(self, vial, cap, phase):
        spec = self.specs(vial)
        pos, _ = self.current_pose(cap)
        target = pos + (spec["cap_grasp_z_m"] - spec["cap_center_mm"] * .001) * UP
        self.transit("R", target + .040 * UP, f"{phase}_approach")
        self.contacts["grasp"] = {"arm": "R", "entity_id": cap, "affordance": "shell"}
        self.linear("R", target, f"{phase}_align")
        self.grip(cap, "shell", spec["cap_diameter_mm"] * .0005, phase)
        self.attach(cap, R_ANCHOR)
        self.capture(phase, mark={"kind": "cap_attached", "entity_id": cap})

    def open_vial(self, vial, *, allow_open):
        cap = self.before["vials"][vial]["cap_id"]
        self.at_clamp(vial, cap, opening=True, allow_open=allow_open)
        self.pick_cap(vial, cap, "cap_grasp")
        self.set_context("closed_caps", cap)
        self.rotate_thread(vial, cap, opening=True)
        self.lift_to("R", .032, "cap_extraction_clear")
        location = self.after["caps"][cap]["location"]
        pos, quat = self.scene.pose(self.after, cap)
        self.orient_held(cap, quat, "cap_park_align")
        target = self.body_shift("R", cap, pos)
        self.transit("R", target + .035 * UP, "cap_park_approach", carrying=True)
        self.set_context("cap_slots", cap, location)
        self.linear("R", target, "cap_park")
        self.seat_check(cap, pos, quat)
        del self.attachments[cap]
        self.capture("cap_park", mark={"kind": "cap_parked", "entity_id": cap, "location": location})
        self.release("cap_park_release")
        self.lift_to("R", .041, "cap_park_retract")
        self.contacts.pop("grasp", None)
        self.clamp(vial, close=False)
        self.move_vial(vial, self.after["vials"][vial]["location"], self.scene.pose(self.after, vial),
                       allow_open=allow_open)
        self.changed.add(cap)
        self.targets[cap] = (pos, quat)
        self.targets[vial] = self.scene.pose(self.after, vial)
        self.return_rotary_home()

    def return_rotary_home(self):
        self.home("R")
        spin = float(self.data.qpos[self.scene.spin_qpos])
        nearest_aligned = round(spin / pi) * pi
        if abs(spin - nearest_aligned) > 1e-9:
            self.linear("R", self.tcp("R"), "rotary_reindex", spin=nearest_aligned)

    def close_vial(self, vial, *, allow_open):
        cap = self.before["vials"][vial]["cap_id"]
        self.at_clamp(vial, cap, opening=False, allow_open=allow_open)
        self.pick_cap(vial, cap, "cap_park_pick")
        self.lift_to("R", .042, "cap_park_lift")
        self.set_context("cap_slots", cap)
        vial_pos, vial_quat = self.current_pose(vial)
        spec = self.specs(vial)
        closed = vial_pos + (spec["capped_height_mm"] - spec["cap_height_mm"] / 2) * .001 * UP
        release_quat = quat_product(axial_quat(spec["thread_turn_rad"]), vial_quat)
        self.orient_held(cap, release_quat, "cap_thread_align")
        high = self.body_shift("R", cap, closed + self.thread_clearance(vial) * UP)
        self.transit("R", high + .028 * UP, "cap_thread_approach", carrying=True)
        self.linear("R", high, "cap_thread_axial_alignment")
        self.rotate_thread(vial, cap, opening=False)
        self.seat_check(cap, closed, vial_quat)
        self.attach(cap, vial)
        self.set_context("closed_caps", cap, vial)
        self.contacts.pop("thread", None)
        self.capture("cap_seated", mark={"kind": "cap_closed_sim", "entity_id": cap, "vial_id": vial})
        self.release("cap_seated_release")
        self.lift_to("R", .040, "cap_seated_retract")
        self.contacts.pop("grasp", None)
        self.clamp(vial, close=False)
        self.move_vial(vial, self.after["vials"][vial]["location"], self.scene.pose(self.after, vial), cap=cap)
        self.targets[cap] = self.scene.pose(self.after, cap)
        self.targets[vial] = self.scene.pose(self.after, vial)
        self.return_rotary_home()

    def attach_tip(self, tip):
        point, _ = self.current_pose(tip)
        self.transit("L", point + .052 * UP, "tip_mount_approach")
        self.contacts["tip_socket"] = tip
        self.linear("L", point, "tip_mount")
        self.attach(tip, L_ANCHOR)
        self.capture("tip_mount", mark={"kind": "tip_attached", "entity_id": tip})
        self.lift_to("L", .050, "tip_mount_lift")
        self.set_context("tip_slots", tip)
        self.contacts.pop("tip_socket", None)
        self.home("L")
        self.changed.add(tip)

    def eject_tip(self, tip):
        end, quat = self.scene.pose(self.after, tip)
        release = end + .145 * UP
        self.transit("L", self.body_shift("L", tip, release), "tip_eject_approach", carrying=True)
        pos, pose_quat = self.current_pose(tip)
        self.contacts["tip_socket"] = tip
        self.set_context("tip_slots", tip, self.after["tips"][tip]["location"])
        self.contacts["free_tips"] = {tip: self.after["tips"][tip]["location"]}
        del self.attachments[tip]
        self.capture("tip_eject", mark={"kind": "tip_released", "entity_id": tip})
        index = self.scene.mocaps[tip]
        fall = float(np.linalg.norm(end - pos))
        if 2 * np.arccos(np.clip(abs(pose_quat @ quat), 0.0, 1.0)) > POSE_ANGLE_ERROR_RAD:
            raise MotionRejected("waste tip pose requires an unsupported turn during free drop")
        count = max(1, ceil(fall / (MAX_TCP_STEP_M * .999)))
        duration = sqrt(2 * fall / 9.81)
        for step in range(1, count + 1):
            ratio = step / count
            self.data.mocap_pos[index] = pos + ratio * (end - pos)
            self.anchor_motion()
            self.capture("tip_eject_drop", duration=duration * (sqrt(ratio) - sqrt((step - 1) / count)))
        self.contacts.pop("tip_socket", None)
        self.contacts.pop("free_tips", None)
        self.seat_check(tip, end, quat)
        self.home("L")
        self.changed.add(tip)
        self.targets[tip] = (end, quat)

    def liquid(self, step):
        vial = step["vial_id"]
        tip = self.before["device"].get("tip_id")
        if tip is None or self.before["vials"][vial]["cap_id"] in self.contacts["closed_caps"]:
            raise MotionRejected("liquid skill requires an attached tip and an uncapped vial")
        action = step["kind"]
        volume = int(step.get("volume_uL", 0))
        spec = self.specs(vial)
        position, _ = self.current_pose(vial)
        mouth_z = spec["glass_height_mm"] * .001
        radius = (spec["body_diameter_mm"] / 2 - spec["wall_mm"]) * .001
        floor = spec["bottom_mm"] * .001
        before, after = self.liquids[vial], self.after["vials"][vial]["liquid"]["volume_uL"]
        effective = before - volume if action in ("aspirate", "mix") else after
        surface = floor + effective * 1e-9 / (pi * radius ** 2)
        if action in ("aspirate", "mix"):
            insertion = min(mouth_z - .001, surface - .001)
            if insertion < floor + .002:
                raise MotionRejected("predicted meniscus leaves no valid aspiration depth", {
                    "kind": "liquid_depth", "vial_id": vial, "remaining_uL": effective})
        else:
            insertion = max(surface + .0015, mouth_z - .003)
            if insertion > mouth_z + .003:
                raise MotionRejected("no non-contact dispense depth remains above the final liquid surface", {
                    "kind": "liquid_depth", "vial_id": vial, "final_uL": after})
        target = position + insertion * UP
        approach = position + (mouth_z + .047) * UP
        self.transit("L", approach, f"{action}_approach")
        self.contacts["tip_vial"] = vial
        self.linear("L", target, f"{action}_enter")
        tip_position, tip_quat = self.current_pose(tip)
        if (np.linalg.norm(tip_position - target) > POSE_ERROR_M
                or rotate(tip_quat, UP)[2] < .99999):
            raise MotionRejected("the mounted tip did not confirm axial endpoint insertion", {"vial_id": vial, "tip_id": tip})
        speed = float(step.get("speed_uL_s", 200))
        if action == "mix":
            for cycle in range(1, int(step.get("cycles", 3)) + 1):
                for pumped, level in (("mix_aspirate", before - volume), ("mix_dispense", before)):
                    self.liquids = dict(self.liquids, **{vial: level})
                    self.capture(pumped, duration=volume / speed, mark={"kind": pumped, "cycle": cycle,
                                 "vial_id": vial, "tip_id": tip, "volume_uL": volume})
        else:
            self.liquids = dict(self.liquids, **{vial: after})
            self.capture(action, duration=volume / speed, mark={"kind": action, "vial_id": vial,
                         "tip_id": tip, "volume_uL": volume})
        self.linear("L", approach, f"{action}_withdraw")
        self.contacts.pop("tip_vial", None)
        self.home("L")
        self.changed.update((vial, tip))
        self.targets[vial] = self.scene.pose(self.after, vial)

    def relocate(self, module, dock):
        pos, quat = self.current_pose(module)
        offset = self.scene.local_offset(module, "module_grasp")
        target = pos + rotate(quat, offset)
        self.transit("R", target + .062 * UP, "module_pick_approach")
        self.contacts["grasp"] = {"arm": "R", "entity_id": module, "affordance": "grip"}
        self.linear("R", target, "module_pick_align")
        self.grip(module, "grip", .012, "module_pick")
        self.attach(module, R_ANCHOR)
        self.capture("module_lift", mark={"kind": "module_attached", "entity_id": module})
        self.lift_to("R", .076, "module_lift")
        self.set_context("docks", module)
        seat, seat_quat = self.scene.dock_pose(dock)
        self.orient_held(module, seat_quat, "module_yaw_align")
        destination = self.body_shift("R", module, seat)
        self.transit("R", destination + .073 * UP, "module_transfer", carrying=True)
        self.set_context("docks", module, dock)
        self.linear("R", destination, "module_place")
        self.seat_check(module, seat, seat_quat)
        del self.attachments[module]
        self.capture("module_place", mark={"kind": "module_seated", "entity_id": module, "dock_id": dock})
        self.release("module_place_release")
        self.lift_to("R", .069, "module_place_retract")
        self.contacts.pop("grasp", None)
        self.return_rotary_home()
        self.changed.add(module)
        self.targets[module] = (seat, seat_quat)
        descendants = [entity for entity, link in self.attachments.items() if link["anchor_body"] == module]
        descendants += [entity for entity, link in self.attachments.items() if link["anchor_body"] in descendants]
        for entity in descendants:
            self.changed.add(entity)
            self.targets[entity] = self.scene.pose(self.after, entity)

    def prepare(self, step):
        kind = step["kind"]
        if kind in ("open_vial", "close_vial"):
            motion = self.open_vial if kind == "open_vial" else self.close_vial
            motion(step["vial_id"], allow_open=step.get("allow_open_vial_transport", False))
        elif kind == "attach_tip":
            self.attach_tip(step["tip_id"])
        elif kind == "eject_tip":
            self.eject_tip(step["tip_id"])
        elif kind in ("aspirate", "dispense", "mix"):
            self.liquid(step)
        elif kind == "relocate_module":
            self.relocate(step["module_id"], step["dock_id"])
        elif kind == "move_vial":
            vial = step["vial_id"]
            cap = self.before["vials"][vial]["cap_id"]
            self.move_vial(vial, self.after["vials"][vial]["location"], self.scene.pose(self.after, vial),
                           cap=cap if cap in self.contacts["closed_caps"] else None,
                           allow_open=step.get("allow_open_vial_transport", False))
            self.targets[vial] = self.scene.pose(self.after, vial)
            self.return_rotary_home()
        else:
            raise MotionRejected("no physical motion skill handles this step", {"kind": kind})
        self.capture("finish")
