"""MuJoCo scene for the single-module workspace reconstruction experiment."""

from dataclasses import dataclass
from math import pi
import xml.etree.ElementTree as ET

import mujoco
import numpy as np

import layout as lab
from harness_standard import ASSETS, CARRIER, FOOTPRINT, MODULE, SEAT_Z, SPEC, dock_pose, module_boxes, vial_origins
from scene import add_vial_body, camera, draft_points, node, yaw_quaternion

ENV = 8
PAYLOAD = 16
TABLE_BOUNDS = (-.725, .725, -.515, .235)
OPEN_JAW = .021
CLOSED_JAW = CARRIER["grip"]["size_mm"][0] * .0005 - (.0065 - .0027)
SCENARIOS = ("clear", "occupied", "detour", "blocked")


@dataclass(frozen=True)
class Box:
    name: str
    center: np.ndarray
    size: np.ndarray

    @property
    def bounds(self):
        return self.center - self.size / 2, self.center + self.size / 2

    def moved(self, offset):
        return Box(self.name, self.center + offset, self.size)


def box(name, xy, footprint, height):
    return Box(name, np.array((*xy, height / 2)), np.array((*footprint, height)))


def penetration(a, b):
    alo, ahi = a.bounds
    blo, bhi = b.bounds
    return bool(np.all(np.minimum(ahi, bhi) - np.maximum(alo, blo) > .0001))


def add_box(parent, part, *, contype, affinity=0, rgba=(0, 0, 0, 0)):
    node(parent, "geom", name=part.name, type="box", pos=part.center, size=part.size / 2,
         contype=contype, conaffinity=affinity, rgba=rgba)


def stage_position(seed):
    rng = np.random.default_rng(seed)
    ranges = SPEC["workcell"]["staging_range_mm"]
    return np.array((rng.uniform(*ranges["x"]), rng.uniform(*ranges["y"]), 0.0)) * .001


class PlanningScene:
    def __init__(self, workcell, scenario):
        if scenario not in SCENARIOS:
            raise ValueError(f"Unknown scenario {scenario}")
        self.workcell = workcell
        self.scenario = scenario
        self.docks = {entry["id"]: dock_pose(entry) for entry in SPEC["workcell"]["docks"]}
        self.payload = [Box(f"payload_{name}", np.array(center) * .001, np.array(size) * .001)
                        for name, center, size in module_boxes()]
        self.obstacles = []
        self.homes = {side: np.array(draft_points()[f"{side}00"]) for side in ("L", "R")}
        self.home_q = {side: workcell.solve(side, workcell.to_world(*point)) for side, point in self.homes.items()}
        self.assets = dict(workcell.mesh_assets)
        xml = ET.fromstring(workcell.xml)
        xml.set("model", "ChemClaw Harness | autonomous workspace reconstruction")
        world = xml.find("worldbody")
        bench = world.find("body[@name='aluminum_bench']")
        bench.remove(bench.find("body[@name='mixing_bottle_module']"))
        camera(bench, "rebuild_overhead", (.035, -.095, 1.13), (.035, -.095, 0), (0, 1, 0), 39)
        for name in ("vial_child", "cap_child", "T1", "T2", "liquid"):
            world.remove(world.find(f"body[@name='{name}']"))
        for name in ("standard_dock", "standard_carrier"):
            filename = f"{name}.stl"
            self.assets[filename] = (ASSETS / filename).read_bytes()
            node(xml.find("asset"), "mesh", name=name, file=filename, scale=(.001, .001, .001))
        footprints = tuple(n * .001 for n in FOOTPRINT)
        self.add_obstacle(bench, box("env_mother_rack", lab.STOCK_RACK_CENTER, footprints, .082))
        self.add_obstacle(bench, box("env_tip_pipette", lab.TIP_BOX_CENTER,
                                    tuple(n * .001 for n in lab.TIP_BOX_OUTER_MM), lab.TIP_DECK_Z + .004))
        self.add_obstacle(bench, box("env_tip_waste", lab.WASTE_CENTER, (.107, .097), .096))
        self.add_obstacle(bench, box("env_parallel_clamp", (-.0215, -.155), (.141, .066), .068))
        for index, center in enumerate(lab.SAMPLE_RACK_CENTERS):
            self.add_obstacle(bench, box(f"env_sample_rack_{index + 1}", center, footprints[::-1], .060))
        self.add_obstacle(bench, box("env_rear_wall", (0, .325), (3.6, .024), 1.52))
        for name, pose in self.docks.items():
            node(bench, "geom", name=f"visible_{name}", type="mesh", mesh="standard_dock",
                 pos=(*pose[:2], 0), rgba=(.22, .47, .49, 1))
            self.add_obstacle(bench, box(f"env_{name}", pose[:2], footprints, SEAT_Z))
        for name in (("D0",) if scenario == "occupied" else ("D0", "D1") if scenario == "blocked"
                     else ("D1",) if scenario == "detour" else ()):
            self.add_obstacle(bench, box(f"occupied_{name}", self.docks[name][:2], (.112, .080), .073),
                              rgba=(.73, .25, .17, 1))
        if scenario == "detour":
            self.add_obstacle(bench, box("transport_barrier", (-.027, -.075), (.095, .035), .214),
                              rgba=(.73, .25, .17, 1))
        module = node(world, "body", name=MODULE["id"], mocap="true", pos=workcell.to_world(-.05, .07, 0),
                      quat=yaw_quaternion(workcell.bench_yaw))
        node(module, "geom", name="carrier_visual", type="mesh", mesh="standard_carrier",
             rgba=(.93, .57, .18, 1))
        node(module, "geom", name="rack_visual", type="mesh", mesh=MODULE["rack_asset"],
             pos=(0, 0, CARRIER["height_mm"] * .001), rgba=(.93, .95, .91, 1))
        for origin in vial_origins().values():
            add_vial_body(module, lab.SAMPLE_BOTTLE, np.array(origin) * .001)
        for part in self.payload:
            add_box(module, part, contype=PAYLOAD)
        for side, own, other in (("R", 1, 2), ("L", 2, 1)):
            chain = world.find(f"body[@name='{side}_base']")
            for geom in chain.iter("geom"):
                old_affinity = int(geom.get("conaffinity", other | 4))
                geom.set("contype", str(own))
                geom.set("conaffinity", str(old_affinity | ENV | PAYLOAD))
        ET.indent(xml)
        self.xml = ET.tostring(xml, encoding="unicode")
        self.model = mujoco.MjModel.from_xml_string(self.xml, self.assets)
        self.data = mujoco.MjData(self.model)
        self.joints = {side: np.array([self.model.joint(f"{side}_j{i}").qposadr[0] for i in range(1, 7)])
                       for side in ("L", "R")}
        self.jaws = np.array([self.model.joint(f"rotary_slide_{sign}").qposadr[0] for sign in (-1, 1)])
        self.parallel = np.array([self.model.joint(f"parallel_slide_{sign}").qposadr[0] for sign in (-1, 1)])
        self.module_mocap = int(self.model.body(MODULE["id"]).mocapid[0])
        self.grip_geom = self.model.geom("payload_grip").id
        self.finger_bodies = {self.model.body(f"rotary_finger_{i}").id for i in (-1, 1)}
        self.last_issue = ""
        workcell.apply(0)
        for name in ("vial_A", "vial_B", "cap_A", "cap_B"):
            old, new = (int(model.body(name).mocapid[0]) for model in (workcell.model, self.model))
            self.data.mocap_pos[new] = workcell.data.mocap_pos[old]
            self.data.mocap_quat[new] = workcell.data.mocap_quat[old]
        self.data.mocap_quat[self.module_mocap] = yaw_quaternion(workcell.bench_yaw)

    def add_obstacle(self, bench, obstacle, rgba=(0, 0, 0, 0)):
        self.obstacles.append(obstacle)
        add_box(bench, obstacle, contype=ENV, rgba=rgba)

    def module_issue(self, pose):
        for part in self.payload:
            moved = part.moved(pose)
            lo, hi = moved.bounds
            xmin, xmax, ymin, ymax = TABLE_BOUNDS
            if not (xmin <= lo[0] and hi[0] <= xmax and ymin <= lo[1] and hi[1] <= ymax and lo[2] >= -.0001):
                return f"{part.name} outside tabletop"
            for obstacle in self.obstacles:
                if penetration(moved, obstacle):
                    return f"{part.name} intersects {obstacle.name}"
        return ""

    def apply(self, q, module_pose, jaw):
        for side in ("L", "R"):
            self.data.qpos[self.joints[side]] = q[side]
        self.data.qpos[self.jaws] = jaw
        self.data.qpos[self.parallel] = .021
        self.data.mocap_pos[self.module_mocap] = self.workcell.to_world(*module_pose)
        mujoco.mj_forward(self.model, self.data)

    def check(self, side, tool, module_pose, jaw=OPEN_JAW):
        """Return joint values if the pose is reachable and all included checks pass."""
        self.last_issue = self.module_issue(module_pose)
        if self.last_issue:
            return None
        try:
            xyz = self.workcell.to_world(*tool)
            q = self.workcell.solve(side, xyz)
        except ValueError:
            self.last_issue = f"{side} vertical-tool inverse kinematics or joint limits"
            return None
        self.apply({**self.home_q, side: q}, module_pose, jaw)
        residual = np.linalg.norm(self.data.site(f"{side}_tool").xpos - xyz)
        if residual > 1e-5:
            self.last_issue = f"{side} forward-kinematics residual exceeds 0.01 mm"
            return None
        for contact in self.data.contact:
            if contact.dist >= -.0001:
                continue
            geoms = (int(contact.geom1), int(contact.geom2))
            if self.grip_geom in geoms and jaw < OPEN_JAW and any(
                self.model.geom_bodyid[g] in self.finger_bodies for g in geoms
            ):
                continue
            bodies = [self.model.geom(g).name or self.model.body(self.model.geom_bodyid[g]).name for g in geoms]
            self.last_issue = f"collision: {' / '.join(bodies)}"
            return None
        return q

    def export(self, folder, frames):
        """Export static inspection keyframes with all visual assets."""
        folder.mkdir(parents=True, exist_ok=True)
        for name, data in self.assets.items():
            folder.joinpath(name).write_bytes(data)
        xml = ET.fromstring(self.xml)
        keys = node(xml, "keyframe")
        for name, frame in frames:
            self.apply({**self.home_q, "R": frame.q}, frame.module, frame.jaw)
            node(keys, "key", name=name, qpos=self.data.qpos,
                 mpos=self.data.mocap_pos.ravel(), mquat=self.data.mocap_quat.ravel())
        ET.indent(xml)
        folder.joinpath("harness_reconstruction.xml").write_text(ET.tostring(xml, encoding="unicode") + "\n", encoding="utf-8")
