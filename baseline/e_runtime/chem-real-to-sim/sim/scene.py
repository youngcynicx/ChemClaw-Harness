"""MuJoCo workcell for kinematic, log-timed playback."""

from bisect import bisect_right
from copy import deepcopy
from math import atan2, cos, pi, sin
from pathlib import Path
import xml.etree.ElementTree as ET

import mujoco
import numpy as np

import layout as lab

from fr3 import FR3, rotation_rpy
from replay import ProcessState, ROOT, demo
from dual_arm_collision import load_config, segment_distance

CAD_ROOT = ROOT.parent / "chemclaw-cad"
CAD_FILES = {
    "rack_base": "通用底座.STL",
    "clamp_base": "夹爪底座1.STL",
    "clamp_spacer": "夹爪底座2.STL",
    "tip_cradle": "塑料盒固定底座1.STL",
    "tip_cradle_plate": "塑料盒固定底座2.STL",
}
WORKCELL_MESHES = (
    "rack_20ml", "rack_2ml", "glass_20ml", "cap_20ml", "glass_2ml", "cap_2ml",
)
BASE_COLOR = (.24, .25, .25, 1)
METAL = (.63, .66, .68, 1)
GRIPPER_DARK = (.105, .107, .109, 1)
WHITE_POLYMER = (.92, .91, .87, 1)
UPRIGHT = (1, 0, 0, 0)
CAD_UP = (.7071067812, .7071067812, 0, 0)


def numbers(*values):
    return " ".join(f"{value:.10g}" for value in values)


def node(parent, tag, **attributes):
    xml_attributes = {}
    for key, value in attributes.items():
        if isinstance(value, (tuple, list, np.ndarray)):
            xml_attributes[key] = numbers(*value)
        else:
            xml_attributes[key] = str(value)
    return ET.SubElement(parent, tag, xml_attributes)


def yaw_quaternion(angle):
    return (cos(angle / 2), 0, 0, sin(angle / 2))


def z_offset(height):
    return np.array((0, 0, height))


def unit(vector):
    return vector / np.linalg.norm(vector)


def camera(parent, name, position, aim, reference_up, fovy):
    back = unit(np.subtract(position, aim))
    right = unit(np.cross(reference_up, back))
    up = np.cross(back, right)
    node(parent, "camera", name=name, pos=position, xyaxes=(*right, *up), fovy=fovy)


def draft_points():
    """Workcell poses in bench coordinates, anchored to the photo-based stations."""
    cap = {key: spec.cap_center_mm * .001 for key, spec in lab.BOTTLES.items()}
    stock_floor = lab.slot_floor("stock")
    sample_floor = lab.slot_floor("small")
    cap_deck = (lab.BASE_HEIGHT_MM + lab.SMALL_PLATE_HEIGHT_MM) * .001
    clamp = lab.CLAMP_POINT
    receiver = lab.mixing_slot(lab.MIXING_ACTIVE_SLOT)
    points = {
        "R00": (.165, -.163, .181),
        "R02": (*lab.stock_slot("A"), stock_floor + cap["A"]),
        "R05": (*clamp, lab.CLAMP_SEAT_Z + cap["A"]),
        "R07": (.199, -.103, .211),
        "R10": (*lab.stock_slot("B"), stock_floor + cap["B"]),
        "R13": (*receiver, sample_floor + cap["child"]),
        "R15": (*clamp, lab.CLAMP_SEAT_Z + cap["child"]),
        "R17": (*lab.sample_slot(0, lab.CAP_SLOT), cap_deck + lab.SAMPLE_BOTTLE.cap_height_mm * .0005),
        "R19": (*clamp, lab.CLAMP_SEAT_Z + cap["child"] + .0037),
        "R21": (*lab.sample_slot(0, lab.PRODUCT_SLOT), sample_floor + cap["child"]),
        "L00": (-.380, -.213, .185),
        "L02": (*lab.tip_slot(0), lab.TIP_TARGET_Z),
        "L05": (*clamp, lab.CLAMP_SEAT_Z + .027),
        "L08": (*receiver, sample_floor + .029),
        "L10": (-.223, -.201, .171),
        "L11.5": (*lab.WASTE_CENTER, .086),
        "L13": (*lab.tip_slot(1), lab.TIP_TARGET_Z),
    }
    approaches = {
        "R01": ("R02", .158), "R03": ("R02", .185),
        "R04": ("R05", .169), "R06": ("R05", .154), "R08": ("R05", points["R05"][2] + .006),
        "R09": ("R10", .141), "R11": ("R10", .148),
        "R12": ("R13", .137), "R14": ("R15", .155),
        "R16": ("R17", .151), "R18": ("R19", .153), "R20": ("R21", .158),
        "L01": ("L02", .145), "L06": ("L05", .133),
        "L07": ("L08", .116), "L09": ("L08", .120),
        "L11": ("L11.5", .156), "L12": ("L13", .145),
    }
    for name, (reference, height) in approaches.items():
        points[name] = (*points[reference][:2], height)
    for prefix, reference, count in (("L03", "L02", 6), ("L14", "L13", 5)):
        u, v, height = points[reference]
        for index in range(1, count + 1):
            points[f"{prefix}.{index}"] = (u, v, height + .014 * index)
    if points.keys() != demo.POINT_LABELS.keys():
        raise ValueError("Draft poses differ from the workflow's required points")
    return points


def make_bench(world, center, yaw):
    bench = node(world, "body", name="aluminum_bench", pos=center, quat=yaw_quaternion(yaw))
    node(bench, "geom", type="box", name="tabletop", size=(.725, .375, .024), pos=(0, -.14, -.024),
         rgba=(.57, .59, .60, 1), contype=4, conaffinity=0)
    for index in range(25):
        v = -.499 + .030 * index
        node(bench, "geom", type="box", size=(.718, .0021, .0005), pos=(0, v, .0003),
             rgba=(.25, .26, .26, 1))
        node(bench, "geom", type="box", size=(.715, .0008, .00015), pos=(0, v + .003, .0003),
             rgba=(.75, .76, .76, 1))
    for u in (-.699, .699):
        for v in (-.489, .207):
            node(bench, "geom", type="box", size=(.026, .028, .389), pos=(u, v, -.454), rgba=METAL)
    for v in (-.499, .214):
        node(bench, "geom", type="box", size=(.722, .017, .031), pos=(0, v, -.073), rgba=BASE_COLOR)

    node(bench, "geom", type="box", size=(1.8, .012, 1.18), pos=(0, .325, .34), rgba=(.83, .81, .76, 1))
    node(bench, "geom", type="box", size=(.79, .039, .012), pos=(.10, .278, .394), rgba=(.92, .90, .85, 1))
    add_tip_stations(bench)
    add_fixed_clamp(bench)
    add_bottle_modules(bench)
    camera(bench, "overview", (.44, -1.69, .99), (0, -.15, .22), (0, 0, 1), 39)
    camera(bench, "overhead", (0, -.15, 1.86), (0, -.15, 0), (0, 1, 0), 37)


def add_box_shell(parent, center, dimensions, bottom, top, rgba, wall=.0018):
    u, v = center
    width, depth = dimensions
    height = top - bottom
    node(parent, "geom", type="box", size=(width / 2, depth / 2, wall),
         pos=(u, v, bottom + wall), rgba=rgba)
    for sign in (-1, 1):
        node(parent, "geom", type="box", size=(wall / 2, depth / 2, height / 2),
             pos=(u + sign * (width - wall) / 2, v, bottom + height / 2), rgba=rgba)
        node(parent, "geom", type="box", size=((width - 2 * wall) / 2, wall / 2, height / 2),
             pos=(u, v + sign * (depth - wall) / 2, bottom + height / 2), rgba=rgba)
        node(parent, "geom", type="box", size=(width / 2 + .001, wall, .0017),
             pos=(u, v + sign * depth / 2, top), rgba=rgba)


def add_tip_stations(bench):
    clear_plastic = (.77, .84, .81, .24)
    yellow = (.98, .80, .12, 1)
    add_box_shell(bench, lab.WASTE_CENTER, (.105, .093), 0, .094, clear_plastic)
    u, v = lab.TIP_BOX_CENTER
    node(bench, "geom", type="mesh", mesh="tip_cradle", pos=(u - .059185, v + .039185, 0),
         quat=CAD_UP, rgba=WHITE_POLYMER)
    node(bench, "geom", type="mesh", mesh="tip_cradle_plate", pos=(u - .054275, v - .034275, .019),
         rgba=WHITE_POLYMER)
    add_box_shell(bench, (u, v), (.110, .070), .021, .099, clear_plastic)
    for sign in (-1, 1):
        node(bench, "geom", type="box", size=(.059, .002, .0027),
             pos=(u, v + sign * .038, lab.TIP_DECK_Z - .0027), rgba=yellow)
        node(bench, "geom", type="box", size=(.002, .038, .0027),
             pos=(u + sign * .057, v, lab.TIP_DECK_Z - .0027), rgba=yellow)
    node(bench, "geom", type="box", size=(.055, .036, .0015),
         pos=(u, v, lab.TIP_DECK_Z - .002), rgba=(.97, .84, .22, .62))
    for x, y in lab.TIP_GRID_MM:
        if (x, y) in lab.TIP_ACTIVE_MM:
            continue
        node(bench, "geom", type="cylinder", size=(.00235, .0015),
             pos=(u + x * .001, v + y * .001, lab.TIP_DECK_Z), rgba=(.94, .92, .73, .9))


def add_fixed_clamp(bench):
    u, v = lab.CLAMP_POINT
    base_u = u - .078
    for mesh, z in (("clamp_base", 0), ("clamp_spacer", .018)):
        node(bench, "geom", type="mesh", mesh=mesh, pos=(base_u - .0445, v + .0275, z),
             quat=CAD_UP, rgba=WHITE_POLYMER)
    node(bench, "geom", type="box", size=(.050, .027, .0195),
         pos=(base_u, v, .0475), rgba=GRIPPER_DARK)
    node(bench, "geom", type="box", size=(.006, .028, .018),
         pos=(base_u + .047, v, .0475), rgba=METAL)
    for sign in (-1, 1):
        finger = node(bench, "body", name=f"parallel_finger_{sign}",
                      pos=(u - .016, v + sign * .0075, .046))
        node(finger, "joint", name=f"parallel_slide_{sign}", type="slide", axis=(0, sign, 0), range=(0, .025))
        node(finger, "geom", type="box", size=(.027, .003, .0075), rgba=METAL)


def add_vial_body(parent, spec, pos=(0, 0, 0)):
    node(parent, "geom", type="mesh", mesh=f"glass_{spec.name}", pos=pos, material="clear_glass")


def add_cap(parent, spec, pos=(0, 0, 0)):
    node(parent, "geom", type="mesh", mesh=f"cap_{spec.name}", pos=pos, material="black_pp")
    liner_pos = (pos[0], pos[1], pos[2] + (spec.cap_height_mm / 2 - 1.28) * .001)
    node(parent, "geom", type="cylinder", size=((spec.mouth_diameter_mm / 2 + .26) * .001, .00025),
         pos=liner_pos, rgba=(.92, .93, .89, 1))


def add_static_bottle(parent, spec, pos):
    add_vial_body(parent, spec, pos)
    add_cap(parent, spec, (pos[0], pos[1], pos[2] + spec.cap_center_mm * .001))


def add_bottle_module(bench, name, center, mesh, yaw=0):
    deck = node(bench, "body", name=name, pos=(*center, 0), quat=yaw_quaternion(yaw))
    node(deck, "geom", type="mesh", mesh="rack_base",
         pos=(-lab.BASE_WIDTH_MM * .0005, lab.BASE_DEPTH_MM * .0005, 0),
         quat=CAD_UP, rgba=WHITE_POLYMER)
    node(deck, "geom", type="mesh", mesh=mesh, pos=(0, 0, lab.BASE_HEIGHT_MM * .001), rgba=WHITE_POLYMER)
    return deck


def add_bottle_modules(bench):
    stock = add_bottle_module(bench, "stock_bottle_module", lab.STOCK_RACK_CENTER, "rack_20ml")
    for name in ("spare_left_front", "spare_left_back"):
        x, y = lab.STOCK_POCKETS_MM[name]
        add_static_bottle(stock, lab.STOCK_BOTTLE, (x * .001, y * .001, lab.slot_floor("stock")))

    mixing = add_bottle_module(bench, "mixing_bottle_module", lab.MIXING_RACK_CENTER, "rack_2ml")
    for pocket in lab.MIXING_SPARE_SLOTS:
        x, y = lab.SAMPLE_POCKETS_MM[pocket]
        add_vial_body(mixing, lab.SAMPLE_BOTTLE, (x * .001, y * .001, lab.slot_floor("small")))

    for i, center in enumerate(lab.SAMPLE_RACK_CENTERS):
        tray = add_bottle_module(bench, f"sample_module_{i + 1}", center, "rack_2ml", pi / 2)
        for j, (x, y) in enumerate(lab.SAMPLE_POCKETS_MM):
            if i == 0 and j in (lab.CAP_SLOT, lab.PRODUCT_SLOT):
                continue
            add_static_bottle(tray, lab.SAMPLE_BOTTLE, (x * .001, y * .001, lab.slot_floor("small")))


def make_tool(body, side, tool_length):
    node(body, "site", name=f"{side}_flange", size=(.005,), rgba=(0, 0, 0, 0))
    node(body, "site", name=f"{side}_tool", pos=(0, 0, tool_length), size=(.004,), rgba=(0, 0, 0, 0))
    node(body, "geom", type="cylinder", size=(.039, .012), pos=(0, 0, .007), rgba=METAL)
    node(body, "geom", type="cylinder", size=(.0395, .0015), pos=(0, 0, -.001),
         rgba=(.29, .66, .80, 1))
    if side == "L":
        node(body, "geom", type="box", size=(.027, .030, .072), pos=(0, 0, .093), rgba=WHITE_POLYMER)
        node(body, "geom", type="cylinder", size=(.0048, .022), pos=(0, 0, tool_length - .059), rgba=GRIPPER_DARK)
        return
    node(body, "geom", type="box", size=(.032, .030, .052), pos=(0, 0, .073), rgba=GRIPPER_DARK)
    node(body, "geom", type="box", size=(.034, .032, .013), pos=(0, 0, .136), rgba=(.075, .075, .073, 1))
    spindle = node(body, "body", name="right_rotary_spindle", pos=(0, 0, tool_length - .035))
    node(spindle, "joint", name="right_spin", axis=(0, 0, 1))
    node(spindle, "geom", type="box", size=(.029, .028, .013), rgba=GRIPPER_DARK)
    for sign in (-1, 1):
        finger = node(spindle, "body", name=f"rotary_finger_{sign}", pos=(sign * .0065, 0, .026))
        node(finger, "joint", name=f"rotary_slide_{sign}", type="slide", axis=(sign, 0, 0), range=(0, .025))
        node(finger, "geom", type="box", size=(.0027, .0060, .013), rgba=METAL)


def make_props(world):
    for key, spec in lab.BOTTLES.items():
        bottle = node(world, "body", name=f"vial_{key}", mocap="true")
        add_vial_body(bottle, spec)
        cap = node(world, "body", name=f"cap_{key}", mocap="true")
        add_cap(cap, spec)
    for key in ("T1", "T2"):
        tip = node(world, "body", name=key, mocap="true")
        node(tip, "geom", type="capsule", size=(.00155, .015), rgba=(.95, .95, .78, .85))
        node(tip, "geom", type="cylinder", size=(.0035, .006), pos=(0, 0, .015),
             rgba=(.93, .91, .66, .93))
    liquid = node(world, "body", name="liquid", mocap="true")
    radius = (lab.SAMPLE_BOTTLE.body_diameter_mm / 2 - lab.SAMPLE_BOTTLE.wall_mm) * .00099
    node(liquid, "geom", name="child_liquid", type="cylinder", size=(radius, .0001), rgba=(.35, .66, .65, 0))


class Workcell:
    def __init__(self, timeline, cad_root=CAD_ROOT, *, left_mirrored=False):
        self.fr3 = FR3()
        self.mirrored = {"R": True, "L": left_mirrored}
        self.calibration = load_config(demo.COLLISION_CONFIG)
        left = self.calibration.left_base_in_right_mm_deg
        if any(abs(value) > 1e-8 for value in left[3:5]):
            raise ValueError("The draft arm solver requires level base frames")
        self.bases = {"R": np.zeros(3), "L": np.array(left[:3]) * .001}
        self.base_yaw = {"R": 0.0, "L": np.deg2rad(left[5])}
        self.tool_lengths = {}
        for side, offset in zip(("R", "L"), (self.calibration.right_tip_in_flange_mm,
                                             self.calibration.left_tip_in_flange_mm), strict=True):
            if offset[:2] != (0, 0) or offset[2] <= 0:
                raise ValueError(f"{side}: draft tool offset must be along local +Z")
            self.tool_lengths[side] = offset[2] * .001
        self.center = (self.bases["L"] + self.bases["R"]) / 2
        direction = self.bases["R"] - self.bases["L"]
        self.bench_yaw = atan2(direction[1], direction[0])
        self.tool_yaw = {"R": self.bench_yaw, "L": self.bench_yaw + pi/2}
        self.world_to_base = {side: rotation_rpy((0, 0, yaw)).T for side, yaw in self.base_yaw.items()}
        points = draft_points()
        self.points = {key: self.to_world(*point) for key, point in points.items()}
        self.mesh_assets = {f"{name}.stl": (cad_root / filename).read_bytes() for name, filename in CAD_FILES.items()}
        self.mesh_assets.update({f"{name}.stl": (lab.ASSET_DIR / f"{name}.stl").read_bytes() for name in WORKCELL_MESHES})
        arm_meshes = self.fr3.mesh_assets(set(self.mirrored.values()))
        self.mesh_assets.update(arm_meshes)
        xml = ET.Element("mujoco", model="ChemClaw FR3 | photo-based RUN-0009 replay")
        node(xml, "compiler", angle="radian", autolimits="true")
        node(xml, "option", gravity=(0, 0, 0))
        defaults = node(xml, "default")
        node(defaults, "geom", contype=0, conaffinity=0)
        visual = node(xml, "visual")
        node(visual, "global", offwidth=1280, offheight=800, azimuth=125, elevation=-29)
        node(visual, "headlight", ambient=(.43, .43, .43), diffuse=(.56, .56, .56))
        node(visual, "rgba", haze=(.52, .59, .67, 1))
        asset = node(xml, "asset")
        node(asset, "material", name="clear_glass", rgba=(.84, .92, .94, .28), specular=.88, shininess=.8)
        node(asset, "material", name="black_pp", rgba=(.11, .105, .10, 1), specular=.31, shininess=.24)
        node(asset, "texture", name="sky", type="skybox", builtin="gradient", rgb1=(.35, .43, .50),
             rgb2=(.09, .12, .15), width=256, height=1024)
        for name in (*CAD_FILES, *WORKCELL_MESHES):
            node(asset, "mesh", name=name, file=f"{name}.stl", scale=(.001, .001, .001))
        for filename in arm_meshes:
            node(asset, "mesh", name=Path(filename).stem, file=filename, maxhullvert=128)
        world = node(xml, "worldbody")
        node(world, "light", diffuse=(.57, .54, .47), pos=(.6, .1, 2.0), dir=(0, 0, -1), directional="true")
        node(world, "geom", type="plane", size=(6, 6, .1), pos=(0, 0, -.85), rgba=(.30, .35, .39, 1))
        make_bench(world, self.center, self.bench_yaw)
        for side in demo.INITIAL_POINTS:
            flange = self.fr3.add_chain(node, world, side, self.bases[side], self.base_yaw[side], self.mirrored[side])
            make_tool(flange, side, self.tool_lengths[side])
        make_props(world)
        ET.indent(xml)
        self.xml = ET.tostring(xml, encoding="unicode")
        self.model = mujoco.MjModel.from_xml_string(self.xml, self.mesh_assets)
        self.data = mujoco.MjData(self.model)
        self.arm_qpos = {
            side: np.array([self.model.joint(f"{side}_j{i}").qposadr[0] for i in range(1, 7)])
            for side in demo.INITIAL_POINTS
        }
        self.jaw_qpos = {
            key: np.array([self.model.joint(f"{key}_slide_{sign}").qposadr[0] for sign in (-1, 1)])
            for key in ("rotary", "parallel")
        }
        self.spin_qpos = self.model.joint("right_spin").qposadr[0]
        self.commands = {
            side: [command for command in timeline.commands if command.side == side] for side in demo.INITIAL_POINTS
        }
        self.state_times = [0.0]
        self.states = [ProcessState.initial()]
        current = ProcessState.initial()
        for command in sorted(timeline.commands, key=lambda command: command.end):
            current.update(command)
            self.state_times.append(command.end)
            self.states.append(deepcopy(current))

    def to_world(self, u, v, z):
        c, s = cos(self.bench_yaw), sin(self.bench_yaw)
        return self.center + np.array((u * c - v * s, u * s + v * c, z))

    def solve(self, side, tool):
        target = self.world_to_base[side] @ (tool - self.bases[side])
        yaw = self.tool_yaw[side] - self.base_yaw[side]
        return self.fr3.solve_tool_down(target, yaw, self.tool_lengths[side], self.mirrored[side])

    def motion(self, now, side):
        tool = self.points[demo.INITIAL_POINTS[side]]
        spin = 0.0
        rotary = parallel = .021
        for command in self.commands[side]:
            if now < command.start:
                break
            next_tool, next_spin, next_rotary, next_parallel = tool, spin, rotary, parallel
            if isinstance(command.action, str):
                next_tool = self.points[command.point]
            elif command.cap is not None:
                next_tool = tool + z_offset(command.cap.lift_mm * .001)
                next_spin = spin + np.deg2rad(command.cap.angle_deg)
            elif isinstance(command.action, demo.JawCommand):
                if command.action.device == demo.ROTARY:
                    next_rotary = {100: .0028, 500: .0107, 1000: .021}[command.action.target]
                else:
                    next_parallel = {100: .00125, 500: .0091, 1000: .021}[command.action.target]
            if now < command.end:
                fraction = (now - command.start) / (command.end - command.start)
                return (tool + fraction * (next_tool - tool), spin + fraction * (next_spin - spin),
                        rotary + fraction * (next_rotary - rotary), parallel + fraction * (next_parallel - parallel))
            tool, spin, rotary, parallel = next_tool, next_spin, next_rotary, next_parallel
        return tool, spin, rotary, parallel

    def apply(self, now):
        right, spin, rotary, parallel = self.motion(now, "R")
        left, *_ = self.motion(now, "L")
        self.data.qpos[self.arm_qpos["R"]] = self.solve("R", right)
        self.data.qpos[self.arm_qpos["L"]] = self.solve("L", left)
        self.data.qpos[self.spin_qpos] = spin
        self.data.qpos[self.jaw_qpos["rotary"]] = rotary
        self.data.qpos[self.jaw_qpos["parallel"]] = parallel
        self.data.time = now
        state = self.states[bisect_right(self.state_times, now) - 1]
        self.place_props(state, right, left, spin)
        mujoco.mj_forward(self.model, self.data)
        return right, left, state

    def park(self, name, position, orientation=UPRIGHT):
        mocap_id = self.model.body(name).mocapid[0]
        self.data.mocap_pos[mocap_id] = position
        self.data.mocap_quat[mocap_id] = orientation

    def place_props(self, state, right, left, spin):
        for key, position in state.bottles.items():
            anchor = right if position == "rotary" else self.points[position]
            cap_height = lab.BOTTLES[key].cap_center_mm * .001
            base = anchor - z_offset(cap_height)
            self.park(f"vial_{key}", base)
            held_cap = (key == "child" and state.rotary == "child_cap") or (key != "child" and key == state.rotary)
            if held_cap:
                cap_pos, cap_quat = right, yaw_quaternion(self.tool_yaw["R"] - spin)
            elif key == "child" and not state.closed[key]:
                cap_pos, cap_quat = self.points["R17"], UPRIGHT
            else:
                cap_pos, cap_quat = base + z_offset(cap_height), UPRIGHT
            self.park(f"cap_{key}", cap_pos, cap_quat)
            if key == "child":
                self.place_liquid(base, state.dispensed_ul)
        for tip, place in state.tips.items():
            if place == "pipette":
                center, quat = left + z_offset(.017), UPRIGHT
            elif place == "rack":
                point = "L02" if tip == "T1" else "L13"
                center, quat = self.points[point] + z_offset(.017), UPRIGHT
            else:
                u, v = lab.WASTE_CENTER
                offset = -.014 if tip == "T1" else .014
                center, quat = self.to_world(u + offset, v, .006), CAD_UP
            self.park(tip, center, quat)

    def place_liquid(self, base, volume_ul):
        geom = self.model.geom("child_liquid")
        half = volume_ul * 1e-9 / (2 * pi * geom.size[0] ** 2)
        geom.size[1] = max(half, .0001)
        geom.rgba[3] = float(volume_ul > 0)
        self.park("liquid", base + z_offset(half + lab.SAMPLE_BOTTLE.bottom_mm * .001))

    def tool_clearance_mm(self):
        left = self.data.site("L_flange").xpos
        right = self.data.site("R_flange").xpos
        axes_distance = segment_distance(left, self.data.site("L_tool").xpos, right, self.data.site("R_tool").xpos)
        return axes_distance * 1000 - self.calibration.left_radius_mm - self.calibration.right_radius_mm

    def export(self, directory: Path):
        directory.mkdir(parents=True, exist_ok=True)
        for name, geometry in self.mesh_assets.items():
            (directory / name).write_bytes(geometry)
        self.apply(0)
        xml = ET.fromstring(self.xml)
        keyframes = node(xml, "keyframe")
        node(keyframes, "key", name="home", qpos=self.data.qpos,
             mpos=self.data.mocap_pos.ravel(), mquat=self.data.mocap_quat.ravel())
        ET.indent(xml)
        (directory / "chemclaw.xml").write_text(ET.tostring(xml, encoding="unicode") + "\n", encoding="utf-8")
