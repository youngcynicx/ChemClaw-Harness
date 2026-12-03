"""Add a movable uncapped vial and pipette tip to the frozen Harness scene."""

from dataclasses import dataclass
from math import degrees, isfinite, pi
import xml.etree.ElementTree as ET

import mujoco
import numpy as np

import layout as lab
from fr3 import rotation_rpy
from harness_standard import GRASP_TCP, vial_origins
from harness_v02_specs import (ACTIVE, INSERTION_DEPTH, MIX, PICK_HEIGHT, TIP_LENGTH, TIP_RADIUS,
                              VIAL_JAW, from_xpose, mixing_spec)
from rebuild_motion import Infeasible
from rebuild_scene import CLOSED_JAW, ENV, OPEN_JAW, PAYLOAD, PlanningScene
from scene import add_vial_body, camera, node, yaw_quaternion
from validation import rotation_error_deg

MOBILE_VIAL = 32
PENETRATION_TOLERANCE = .0001
MAX_FK_ERROR = 1e-5
MAX_FK_ANGLE_DEG = .001
BODY_RADIUS = lab.SAMPLE_BOTTLE.body_diameter_mm * .0005
MOUTH_RADIUS = lab.SAMPLE_BOTTLE.mouth_diameter_mm * .0005
INNER_NECK_RADIUS = MOUTH_RADIUS - lab.SAMPLE_BOTTLE.wall_mm * .001
MOUTH_HEIGHT = lab.SAMPLE_BOTTLE.glass_height_mm * .001
BODY_HEIGHT = lab.SAMPLE_BOTTLE.shoulder_mm * .001


@dataclass(frozen=True)
class Frame:
    phase: str
    left: tuple
    right: tuple
    module: tuple
    vial: tuple
    jaw: float
    volume_ul: int
    vial_held: bool = False
    carrier_held: bool = False
    tip_in_vial: bool = False


@dataclass(frozen=True)
class Check:
    q_left: tuple
    q_right: tuple
    max_fk_error_mm: float
    max_orientation_error_deg: float
    min_joint_margin_deg: float
    model_seating_contact_count: int
    model_tip_contact_count: int
    carrier_contact_count: int


class SkillsScene(PlanningScene):
    def __init__(self, workcell, obstacles=()):
        super().__init__(workcell, "clear")
        original_model, original_data = self.model, self.data
        xml = ET.fromstring(self.xml)
        xml.set("model", "ChemClaw Harness v0.2 | dynamic skills")
        world = xml.find("worldbody")
        bench = world.find("body[@name='aluminum_bench']")
        for obstacle in obstacles:
            self.add_obstacle(bench, obstacle, rgba=(.76, .22, .14, 1))
        module = world.find(f"body[@name='{MIX}']")
        for visual in module.findall("geom[@mesh='glass_2ml']"):
            module.remove(visual)
        moving_name = f"payload_vial_{ACTIVE}"
        module.remove(module.find(f"geom[@name='{moving_name}']"))
        self.payload = [part for part in self.payload if part.name != moving_name]
        for index, origin in vial_origins().items():
            if str(index) != ACTIVE:
                add_vial_body(module, lab.SAMPLE_BOTTLE, np.asarray(origin) * .001)
        for geom in xml.iter("geom"):
            if int(geom.get("contype", 0)) in (1, 2, 4, ENV, PAYLOAD):
                geom.set("conaffinity", str(int(geom.get("conaffinity", 0)) | MOBILE_VIAL))
        for dock, center in self.docks.items():
            x, y, _ = center
            camera(bench, f"skill_{dock}", (x + .26, y - .36, .42), (x, y, .075), (0, 0, 1), 40)
        left_flange = world.find(".//body[@name='L_flange_body']")
        node(left_flange, "geom", name="loaded_pipette_tip", type="cylinder", size=(TIP_RADIUS, TIP_LENGTH / 2),
             pos=(0, 0, workcell.tool_lengths["L"] - TIP_LENGTH / 2),
             rgba=(.99, .92, .64, 1), contype=2, conaffinity=1 | 4 | ENV | PAYLOAD | MOBILE_VIAL)
        vial = node(world, "body", name="active_sample_vial", mocap="true")
        add_vial_body(vial, lab.SAMPLE_BOTTLE)
        # Use conservative solid envelopes. The two permitted cavities are checked independently.
        node(vial, "geom", name="active_vial_body", type="cylinder", size=(BODY_RADIUS, BODY_HEIGHT / 2),
             pos=(0, 0, BODY_HEIGHT / 2), rgba=(0, 0, 0, 0), contype=MOBILE_VIAL)
        node(vial, "geom", name="active_vial_neck", type="cylinder",
             size=(MOUTH_RADIUS, (MOUTH_HEIGHT - BODY_HEIGHT) / 2),
             pos=(0, 0, (MOUTH_HEIGHT + BODY_HEIGHT) / 2), rgba=(0, 0, 0, 0), contype=MOBILE_VIAL)
        node(vial, "geom", name="simulated_sample_liquid", type="cylinder", size=(.00495, .0001),
             pos=(0, 0, .0015), rgba=(.12, .65, .75, 0))
        ET.indent(xml)
        self.xml = ET.tostring(xml, encoding="unicode")
        self.model = mujoco.MjModel.from_xml_string(self.xml, self.assets)
        self.data = mujoco.MjData(self.model)
        for name in ("vial_A", "vial_B", "cap_A", "cap_B"):
            previous, current = (int(model.body(name).mocapid[0]) for model in (original_model, self.model))
            self.data.mocap_pos[current] = original_data.mocap_pos[previous]
            self.data.mocap_quat[current] = original_data.mocap_quat[previous]
        self.module_mocap = int(self.model.body(MIX).mocapid[0])
        self.vial_mocap = int(self.model.body("active_sample_vial").mocapid[0])
        quat = yaw_quaternion(workcell.bench_yaw)
        self.data.mocap_quat[self.module_mocap] = self.data.mocap_quat[self.vial_mocap] = quat
        self.grip_geom = self.model.geom("payload_grip").id
        self.deck_geom = self.model.geom("payload_deck").id
        self.tip_geom = self.model.geom("loaded_pipette_tip").id
        self.vial_geom = self.model.geom("active_vial_body").id
        self.vial_geoms = {self.vial_geom, self.model.geom("active_vial_neck").id}
        self.liquid_geom = self.model.geom("simulated_sample_liquid").id
        self.fingers = tuple(g for g in range(self.model.ngeom)
                             if self.model.body(self.model.geom_bodyid[g]).name.startswith("rotary_finger_"))
        self.expected_rotations = {side: rotation_rpy((pi, 0, workcell.tool_yaw[side])) for side in ("L", "R")}
        self.solver_cache = {}
        self.slots = np.asarray([slot.xyz for slot in mixing_spec().slots.values()])
        self.self_pairs = self._self_pairs()
        # MuJoCo's automatic contact pass can filter two bodies welded to the
        # world, including independently positioned mocap bodies.
        self.vial_fixture_pairs = [
            (vial, geom) for vial in sorted(self.vial_geoms) for geom in range(self.model.ngeom)
            if self.model.geom_contype[geom] in (4, ENV, PAYLOAD)
        ]

    def _self_pairs(self):
        pairs = []
        for side, mask in (("L", 2), ("R", 1)):
            links = [self.model.geom(f"{side}_{name}").id for name in
                     ("base_link", "shoulder_link", "upperarm_link", "forearm_link",
                      "wrist1_link", "wrist2_link", "wrist3_link")]
            tools = [index for index in range(self.model.ngeom)
                     if self.model.geom_contype[index] == mask and index not in links]
            # Neighbouring link shells and the wrist3/flange assembly share mounting surfaces.
            for index, link in enumerate(links):
                pairs.extend((link, other) for other in links[index + 2:])
                if index < len(links) - 1:
                    pairs.extend((link, tool) for tool in tools)
        return pairs

    def name(self, geom):
        return self.model.geom(geom).name or self.model.body(self.model.geom_bodyid[geom]).name

    def apply_frame(self, frame, q_left, q_right):
        self.data.qpos[self.joints["L"]] = q_left
        self.data.qpos[self.joints["R"]] = q_right
        self.data.qpos[self.jaws] = frame.jaw
        self.data.qpos[self.parallel] = .021
        self.data.mocap_pos[self.module_mocap] = self.workcell.to_world(*frame.module)
        self.data.mocap_pos[self.vial_mocap] = self.workcell.to_world(*frame.vial)
        # This affects rendering only. Liquid volume is a discrete simulation variable.
        half_height = max(.0001, frame.volume_ul * 1e-9 / (2 * pi * .00495**2))
        self.model.geom_size[self.liquid_geom, 1] = half_height
        self.model.geom_pos[self.liquid_geom, 2] = .0013 + half_height
        self.model.geom_rgba[self.liquid_geom, 3] = .94 if frame.volume_ul else 0
        mujoco.mj_forward(self.model, self.data)

    def _solve(self, side, position):
        key = (side, tuple(position))
        if key not in self.solver_cache:
            xyz = self.workcell.to_world(*position)
            try:
                self.solver_cache[key] = self.workcell.solve(side, xyz)
            except ValueError as error:
                raise Infeasible(f"{side} inverse kinematics or joint limits: {error}") from error
        return self.solver_cache[key]

    def seat_clear(self, frame):
        delta = np.asarray(frame.vial) - frame.module
        separation = np.linalg.norm(self.slots[:, :2] - delta[:2], axis=1)
        return (delta[2] >= self.slots[0, 2] - PENETRATION_TOLERANCE
                and np.min(separation) + BODY_RADIUS <= lab.SAMPLE_RING_RADIUS_MM * .001)

    def _tip_clear(self, frame):
        if not frame.tip_in_vial:
            return False
        local, vertical = self.tip_relative_to_vial()
        return (np.linalg.norm(local[:2]) + TIP_RADIUS <= INNER_NECK_RADIUS
                and MOUTH_HEIGHT - INSERTION_DEPTH - MAX_FK_ERROR <= local[2] <= MOUTH_HEIGHT + MAX_FK_ERROR
                and vertical < -.99999)

    def tip_relative_to_vial(self):
        tip = self.data.site("L_tool")
        vial = self.data.body("active_sample_vial")
        rotation = vial.xmat.reshape(3, 3)
        return (rotation.T @ (tip.xpos - vial.xpos),
                float(np.dot(tip.xmat.reshape(3, 3)[:, 2], rotation[:, 2])))

    def confirm_insertion(self, frame):
        local, _ = self.tip_relative_to_vial()
        if not self._tip_clear(frame) or abs(local[2] - (MOUTH_HEIGHT - INSERTION_DEPTH)) > MAX_FK_ERROR:
            raise Infeasible("Pipette tip did not reach the requested vial-neck insertion point")
        return (local * 1000).tolist()

    def _contacts(self, frame):
        seating = tip = carrier = 0
        for contact in self.data.contact:
            if contact.dist >= -PENETRATION_TOLERANCE:
                continue
            first, second = int(contact.geom1), int(contact.geom2)
            pair = {first, second}
            if pair & self.vial_geoms:
                if self.deck_geom in pair and self.seat_clear(frame):
                    seating += 1
                    continue
                if self.tip_geom in pair and self._tip_clear(frame):
                    tip += 1
                    continue
            if (self.grip_geom in pair and pair.intersection(self.fingers) and frame.jaw < OPEN_JAW
                    and frame.phase in ("module_close", "module_carry", "module_release")
                    and np.linalg.norm(np.subtract(frame.right, frame.module) - GRASP_TCP) <= 1e-8):
                carrier += 1
                continue
            raise Infeasible(f"collision {self.name(first)} / {self.name(second)} ({contact.dist * 1000:.3f} mm)")
        for first, second in self.vial_fixture_pairs:
            separation = mujoco.mj_geomDistance(self.model, self.data, first, second, .001, None)
            if separation >= -PENETRATION_TOLERANCE:
                continue
            if second == self.deck_geom and self.seat_clear(frame):
                seating += 1
                continue
            raise Infeasible(f"vial collision {self.name(first)} / {self.name(second)} ({separation * 1000:.3f} mm)")
        for first, second in self.self_pairs:
            separation = mujoco.mj_geomDistance(self.model, self.data, first, second, .001, None)
            if separation < -PENETRATION_TOLERANCE:
                raise Infeasible(f"self collision {self.name(first)} / {self.name(second)} ({separation * 1000:.3f} mm)")
        return seating, tip, carrier

    def confirm_grip(self, *, carrier=False):
        geom = self.grip_geom if carrier else self.vial_geom
        distances = [mujoco.mj_geomDistance(self.model, self.data, geom, finger, .005, None)
                     for finger in self.fingers]
        if len(distances) != 2 or any(abs(value) > PENETRATION_TOLERANCE for value in distances):
            raise Infeasible(f"jaw engagement does not match both grasp surfaces: {distances} m")
        return [value * 1000 for value in distances]

    def check_frame(self, frame):
        issue = self.module_issue(np.asarray(frame.module))
        if issue:
            raise Infeasible(issue)
        if frame.vial_held and np.linalg.norm(np.subtract(frame.right, frame.vial) - (0., 0., PICK_HEIGHT)) > 1e-8:
            raise Infeasible("held vial lost its tool-relative pose")
        if frame.carrier_held and np.linalg.norm(np.subtract(frame.right, frame.module) - GRASP_TCP) > 1e-8:
            raise Infeasible("held carrier lost its tool-relative pose")
        if (not 0 <= frame.jaw <= OPEN_JAW or (frame.vial_held and abs(frame.jaw - VIAL_JAW) > 1e-8)
                or (frame.carrier_held and abs(frame.jaw - CLOSED_JAW) > 1e-8)
                or frame.carrier_held and frame.vial_held):
            raise Infeasible("jaw or attachment state is inconsistent")
        left, right = self._solve("L", frame.left), self._solve("R", frame.right)
        self.apply_frame(frame, left, right)
        errors, orientations, margins = [], [], []
        for side, q, xyz in (("L", left, frame.left), ("R", right, frame.right)):
            site = self.data.site(f"{side}_tool")
            errors.append(float(np.linalg.norm(site.xpos - self.workcell.to_world(*xyz))))
            orientations.append(rotation_error_deg(site.xmat.reshape(3, 3), self.expected_rotations[side]))
            lower, upper = self.workcell.fr3.ranges(self.workcell.mirrored[side])
            margins.append(float(np.min(np.minimum(q - lower, upper - q))))
        if (not all(isfinite(value) for value in (*errors, *orientations, *margins)) or max(errors) > MAX_FK_ERROR
                or max(orientations) > MAX_FK_ANGLE_DEG or min(margins) < -1e-8):
            raise Infeasible("forward kinematics, orientation or joint-limit validation failed")
        counts = self._contacts(frame)
        return Check(tuple(left), tuple(right), max(errors) * 1000, max(orientations),
                     degrees(min(margins)), *counts)

    def read_seat(self):
        return from_xpose(self.data.body(MIX))

    def read_vial_pose(self):
        return from_xpose(self.data.body("active_sample_vial"))
