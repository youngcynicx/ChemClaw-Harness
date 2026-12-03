"""Two movable CAD modules with checked MuJoCo geometry and FK readbacks."""

from dataclasses import dataclass
from math import pi
import xml.etree.ElementTree as ET

import mujoco
import numpy as np

import layout as lab
from fr3 import rotation_rpy
from harness_standard import ASSETS, CARRIER, FOOTPRINT, GRASP_TCP, SEAT_Z, SPEC, module_boxes
from harness_v02_specs import (INSERTION_DEPTH, PICK_HEIGHT, TIP_LENGTH, TIP_RADIUS, VIAL_JAW,
                              from_xpose, initial_world)
from rebuild_motion import Infeasible
from rebuild_scene import CLOSED_JAW, ENV, OPEN_JAW, PAYLOAD, TABLE_BOUNDS, Box, add_box, box
from scene import add_cap, add_vial_body, camera, draft_points, node, yaw_quaternion
from skills_scene import MAX_FK_ANGLE_DEG, MAX_FK_ERROR, MOBILE_VIAL, PENETRATION_TOLERANCE
from validation import rotation_error_deg
from workspace_domain import (MODULES, SAMPLES, STOCK_SLOTS, STOCK_INSERTION, Frame, Ledger,
                              MIX, STOCK, SpatialWorkspace, liquid_surface_m)

CLEARANCE_CAP = .025


class BlockedMotion(Infeasible):
    def __init__(self, reason, **details):
        super().__init__(reason)
        self.evidence = {"reason": reason, **details}


@dataclass(frozen=True)
class CheckedSample:
    q_left: tuple
    q_right: tuple
    clearance_mm: float
    joint_margin_deg: float
    fk_error_mm: float
    angle_error_deg: float

    def q(self, side):
        return self.q_left if side == "L" else self.q_right


def collider(parent, name, xyz, size, mask, shape="box"):
    node(parent, "geom", name=name, type=shape, pos=xyz, size=size, rgba=(0, 0, 0, 0), contype=mask)


class WorkspaceScene:
    """The planning data and live execution data are separate MjData objects."""

    def __init__(self, cell, scenario):
        self.cell, self.scenario = cell, scenario
        original = initial_world(cell)
        self.spatial = SpatialWorkspace(scenario, original.bench, original.arms)
        self.homes = {side: tuple(draft_points()[f"{side}00"]) for side in ("L", "R")}
        self.world_from_bench = np.asarray(original.bench.pose.rotation)
        self.bench_from_world = self.world_from_bench.T
        self.center = cell.center
        self.quat = yaw_quaternion(cell.bench_yaw)
        xml = ET.fromstring(cell.xml)
        xml.set("model", "ChemClaw Harness v0.2-C/D workspace compiler")
        world = xml.find("worldbody")
        bench = world.find("body[@name='aluminum_bench']")
        for name in (STOCK, "mixing_bottle_module", "sample_module_1", "sample_module_2", "sample_module_3"):
            bench.remove(bench.find(f"body[@name='{name}']"))
        for name in ("vial_A", "vial_B", "cap_A", "cap_B", "vial_child", "cap_child", "T1", "T2", "liquid"):
            world.remove(world.find(f"body[@name='{name}']"))
        assets = dict(cell.mesh_assets)
        for name in ("standard_dock", "standard_carrier"):
            filename = f"{name}.stl"
            assets[filename] = (ASSETS / filename).read_bytes()
            node(xml.find("asset"), "mesh", name=name, file=filename, scale=(.001, .001, .001))
        self.xml_assets = assets
        camera(bench, "workspace", (.32, -.99, .83), (.007, -.19, .110), (0, 0, 1), 43)
        camera(bench, "workspace_top", (.015, -.217, 1.16), (.015, -.217, 0), (0, 1, 0), 45)
        for dock in scenario.docks:
            x, y, _ = self.spatial.seats[dock.id]
            camera(bench, f"close_{dock.id}", (x + .245, y - .365, .37), (x, y, .12), (0, 0, 1), 42)
            node(bench, "geom", name=f"visual_{dock.id}", type="mesh", mesh="standard_dock", pos=(x, y, 0),
                 rgba=(.30, .32, .56, 1) if dock.buffer else (.27, .44, .48, 1))
            add_box(bench, box(f"dock_{dock.id}", (x, y), tuple(n * .001 for n in FOOTPRINT), SEAT_Z),
                    contype=ENV)
            if dock.id in scenario.blocked:
                add_box(bench, Box(f"occupied_{dock.id}", np.array((x, y, SEAT_Z + .0365)),
                                   np.array((.112, .080, .073))), contype=ENV, rgba=(.78, .27, .14, 1))
        for obstacle in scenario.obstacles:
            size = np.asarray(obstacle.size_mm) * .001
            center = np.array((*np.asarray(obstacle.xy_mm) * .001, obstacle.base_z_mm * .001 + size[2] / 2))
            add_box(bench, Box(f"obstacle_{obstacle.id}", center, size), contype=ENV, rgba=(.77, .24, .13, 1))
        for obstacle in (
            box("env_tip_pipette", lab.TIP_BOX_CENTER, tuple(n * .001 for n in lab.TIP_BOX_OUTER_MM),
                lab.TIP_DECK_Z + .004),
            box("env_tip_waste", lab.WASTE_CENTER, (.107, .097), .096),
            box("env_parallel_clamp", (-.0215, -.155), (.141, .066), .068),
            box("env_rear_wall", (0, .325), (3.6, .024), 1.52),
        ):
            add_box(bench, obstacle, contype=ENV)
        for module, color in ((MIX, (.94, .59, .17, 1)), (STOCK, (.23, .70, .60, 1))):
            body = node(world, "body", name=module, mocap="true", quat=self.quat)
            node(body, "geom", name=f"carrier_{module}", type="mesh", mesh="standard_carrier", rgba=color)
            node(body, "geom", name=f"rack_{module}", type="mesh", mesh="rack_2ml" if module == MIX else "rack_20ml",
                 pos=(0, 0, CARRIER["height_mm"] * .001), rgba=(.91, .94, .91, 1))
            for name, center, size in module_boxes():
                if name.startswith("vial"):
                    continue
                if name == "deck" and module == STOCK:
                    height = CARRIER["height_mm"] + lab.STOCK_PLATE_HEIGHT_MM
                    center, size = (0, 0, height / 2), (*FOOTPRINT, height)
                collider(body, f"{module}_{name}", np.asarray(center) * .001, np.asarray(size) * .0005, PAYLOAD)
        self.bottles = {**{name: lab.SAMPLE_BOTTLE for name in SAMPLES},
                        **{f"stock-{slot}": lab.STOCK_BOTTLE for slot in STOCK_SLOTS}}
        for name, bottle in self.bottles.items():
            body = node(world, "body", name=name, mocap="true", quat=self.quat)
            add_vial_body(body, bottle)
            shoulder, mouth = bottle.shoulder_mm * .001, bottle.glass_height_mm * .001
            collider(body, f"{name}_body", (0, 0, shoulder / 2),
                     (bottle.body_diameter_mm * .0005, shoulder / 2), MOBILE_VIAL, "cylinder")
            collider(body, f"{name}_neck", (0, 0, (shoulder + mouth) / 2),
                     (bottle.mouth_diameter_mm * .0005, (mouth - shoulder) / 2), MOBILE_VIAL, "cylinder")
            if name.startswith("stock-") and scenario.stock_closed[STOCK_SLOTS.index(name.removeprefix("stock-"))]:
                cap_z = bottle.cap_center_mm * .001
                add_cap(body, bottle, (0, 0, cap_z))
                collider(body, f"{name}_cap", (0, 0, cap_z),
                         (bottle.cap_diameter_mm * .0005, bottle.cap_height_mm * .0005), MOBILE_VIAL, "cylinder")
            radius = (bottle.body_diameter_mm / 2 - bottle.wall_mm) * .00097
            node(body, "geom", name=f"{name}_liquid", type="cylinder", size=(radius, .0001),
                 rgba=(.11, .53, .78, 0) if name in SAMPLES else (.16, .65, .65, 0))
        for side, mask, other in (("L", 2, 1), ("R", 1, 2)):
            chain = world.find(f"body[@name='{side}_base']")
            for geom in chain.iter("geom"):
                geom.set("contype", str(mask))
                geom.set("conaffinity", str(other | 4 | ENV | PAYLOAD | MOBILE_VIAL))
        node(world.find(".//body[@name='L_flange_body']"), "geom", name="pipette_tip", type="cylinder",
             size=(TIP_RADIUS, TIP_LENGTH / 2), pos=(0, 0, cell.tool_lengths["L"] - TIP_LENGTH / 2),
             rgba=(.99, .92, .64, 1), contype=2, conaffinity=1 | 4 | ENV | PAYLOAD | MOBILE_VIAL)
        self.model = mujoco.MjModel.from_xml_string(ET.tostring(xml, encoding="unicode"), assets)
        self.data = mujoco.MjData(self.model)
        self.joints = {side: np.array([self.model.joint(f"{side}_j{i}").qposadr[0] for i in range(1, 7)])
                       for side in ("L", "R")}
        self.jaws = [self.model.joint(f"rotary_slide_{sign}").qposadr[0] for sign in (-1, 1)]
        self.parallel = [self.model.joint(f"parallel_slide_{sign}").qposadr[0] for sign in (-1, 1)]
        self.mocaps = {name: int(self.model.body(name).mocapid[0]) for name in (*MODULES, *self.bottles)}
        self.liquid_geoms = {name: self.model.geom(f"{name}_liquid").id for name in self.bottles}
        self.asset_positions = {module: tuple(slot.xyz for slot in self.spatial.modules[module].slots.values())
                                for module in MODULES}
        self.goals = {side: rotation_rpy((pi, 0, cell.tool_yaw[side])) for side in ("L", "R")}
        self.ranges = {side: cell.fr3.ranges(cell.mirrored[side]) for side in ("L", "R")}
        self.fingers = tuple(g for g in range(self.model.ngeom) if
                             self.model.body(self.model.geom_bodyid[g]).name.startswith("rotary_finger_"))
        self.tip_geom = self.model.geom("pipette_tip").id
        self.names = tuple(self.model.geom(g).name or self.model.body(self.model.geom_bodyid[g]).name
                           for g in range(self.model.ngeom))
        self.owners = tuple(self.model.body(self.model.geom_bodyid[g]).name for g in range(self.model.ngeom))
        self.racks = {self.model.geom(f"{module}_deck").id: module for module in MODULES}
        self.grasps = {name: self.model.geom(f"{name}_{'grip' if name in MODULES else 'body'}").id
                       for name in (*MODULES, *SAMPLES)}
        self.dock_geoms = {self.model.geom(f"dock_{dock.id}").id: dock.id for dock in scenario.docks}
        table = self.model.geom("tabletop").id
        self.base_mounts = {tuple(sorted((table, self.model.geom(f"{side}_base_link").id))) for side in ("L", "R")}
        self.bench_boxes = {index for index in range(self.model.ngeom)
                            if self.model.geom_type[index] == mujoco.mjtGeom.mjGEOM_BOX
                            and self.model.geom_contype[index] in (4, ENV, PAYLOAD)}
        self.dock_payload_pairs = {
            tuple(sorted((fixed, self.model.geom(f"{module}_{part}").id))): (dock, module)
            for fixed, dock in self.dock_geoms.items() for module in MODULES for part in ("deck", "tongue")
        }
        self.near_pairs = self._pairs()
        self.q_cache = {}
        self.check_cache = {}
        self._validate_dock_geometry()

    def _validate_dock_geometry(self):
        xmin, xmax, ymin, ymax = TABLE_BOUNDS
        hx, hy = np.asarray(FOOTPRINT) * .0005
        points = list(self.spatial.seats.values())
        if any(not (xmin <= x - hx <= x + hx <= xmax and ymin <= y - hy <= y + hy <= ymax)
               for x, y, _ in points):
            raise ValueError("Dock lies outside the tabletop")
        if any(abs(x - u) < 2 * hx - PENETRATION_TOLERANCE and abs(y - v) < 2 * hy - PENETRATION_TOLERANCE
               for i, (x, y, _) in enumerate(points) for u, v, _ in points[i + 1:]):
            raise ValueError("Dock mounting plates overlap")

    def _pairs(self):
        mask = self.model.geom_contype
        links = {side: [self.model.geom(f"{side}_{name}").id for name in
                       ("base_link", "shoulder_link", "upperarm_link", "forearm_link",
                        "wrist1_link", "wrist2_link", "wrist3_link")] for side in ("L", "R")}
        explicit = set()
        for side, value in (("L", 2), ("R", 1)):
            tools = [i for i in range(self.model.ngeom) if mask[i] == value and i not in links[side]]
            for idx, link in enumerate(links[side]):
                explicit.update(tuple(sorted((link, other))) for other in links[side][idx + 2:])
                if idx < len(links[side]) - 1:
                    explicit.update(tuple(sorted((link, tool))) for tool in tools)
        active = np.flatnonzero(mask)
        near = set()
        for idx, first in enumerate(active):
            for second in active[idx + 1:]:
                pair = (int(first), int(second))
                if mask[first] == mask[second] and mask[first] in (1, 2):
                    continue
                if self.owners[first] == self.owners[second]:
                    continue
                mobile = {PAYLOAD, MOBILE_VIAL}
                if mask[first] in mobile or mask[second] in mobile:
                    if mask[first] not in (1, 2) and mask[second] not in (1, 2):
                        explicit.add(pair)
                if ((mask[first] in (1, 2) or mask[second] in (1, 2))
                        and mask[first] != mask[second]):
                    near.add(pair)
        return np.asarray(sorted(explicit | near), dtype=int)

    def initial_frame(self):
        return Frame(self.homes["L"], self.homes["R"], OPEN_JAW, self.scenario.start,
                     tuple(self.spatial.seats[dock] for dock in self.scenario.start),
                     tuple(name.removeprefix("sample-") for name in SAMPLES), Ledger(self.scenario.stock_ul))

    def world_position(self, xyz):
        return self.center + self.world_from_bench @ xyz

    def bench_position(self, xyz):
        return self.bench_from_world @ (xyz - self.center)

    def nominal_bottle(self, frame, name, modules):
        if name in SAMPLES:
            slot = frame.sample_slots[SAMPLES.index(name)]
            module = MIX
        else:
            slot, module = name.removeprefix("stock-"), STOCK
        return modules[MODULES.index(module)] + self.spatial.modules[module].slots[slot].xyz

    def apply(self, data, frame, q_left, q_right, *, render=False):
        data.qpos[self.joints["L"]], data.qpos[self.joints["R"]] = q_left, q_right
        data.qpos[self.jaws], data.qpos[self.parallel] = frame.jaw, OPEN_JAW
        held_tcp = None
        if frame.held:
            mujoco.mj_kinematics(self.model, data)
            held_tcp = self.bench_position(data.site("R_tool").xpos)
        modules = np.asarray(frame.positions).copy()
        if frame.held in MODULES:
            modules[MODULES.index(frame.held)] = held_tcp - GRASP_TCP
        for name, xyz in zip(MODULES, modules, strict=True):
            data.mocap_pos[self.mocaps[name]] = self.world_position(xyz)
        for name, bottle in self.bottles.items():
            xyz = (held_tcp - (0., 0., PICK_HEIGHT) if frame.held == name
                   else self.nominal_bottle(frame, name, modules))
            data.mocap_pos[self.mocaps[name]] = self.world_position(xyz)
            if render:
                volume = (frame.ledger.sample_ul[SAMPLES.index(name)] if name in SAMPLES
                          else frame.ledger.stock_ul[STOCK_SLOTS.index(name.removeprefix("stock-"))])
                liquid = self.liquid_geoms[name]
                floor = bottle.bottom_mm * .001
                height = min(liquid_surface_m(bottle, volume) - floor,
                             bottle.shoulder_mm * .001 - floor)
                self.model.geom_size[liquid, 1] = max(.0001, height / 2)
                self.model.geom_pos[liquid, 2] = floor + height / 2
                self.model.geom_rgba[liquid, 3] = .87 if volume else 0
        mujoco.mj_fwdPosition(self.model, data)

    def solve(self, side, xyz):
        key = (side, tuple(xyz))
        if key not in self.q_cache:
            try:
                self.q_cache[key] = self.cell.solve(side, self.world_position(xyz))
            except ValueError as error:
                self.q_cache[key] = str(error)
        q = self.q_cache[key]
        if isinstance(q, str):
            raise BlockedMotion(f"{side} vertical-tool inverse kinematics or joint limit", kind="ik",
                                side=side, tcp_bench_m=list(xyz), detail=q)
        return q

    def tip_local(self, data, name):
        tool, vial = data.site("L_tool"), data.body(name)
        rotation = vial.xmat.reshape(3, 3)
        return (rotation.T @ (tool.xpos - vial.xpos),
                float(tool.xmat.reshape(3, 3)[:, 2] @ rotation[:, 2]))

    def tip_bottle(self, frame):
        if frame.tip is None:
            return None
        module, slot = frame.tip
        if module == STOCK:
            if self.scenario.stock_closed[STOCK_SLOTS.index(slot)]:
                return None
            return f"stock-{slot}"
        return frame.sample_at(slot)

    def tip_clear(self, data, name, *, endpoint=False):
        local, vertical = self.tip_local(data, name)
        bottle = self.bottles[name]
        mouth = bottle.glass_height_mm * .001
        depth = STOCK_INSERTION if name.startswith("stock-") else INSERTION_DEPTH
        lower = mouth - depth
        return (np.linalg.norm(local[:2]) + TIP_RADIUS <= (bottle.mouth_diameter_mm / 2 - bottle.wall_mm) * .001
                and vertical < -.99999 and lower - MAX_FK_ERROR <= local[2] <= mouth + MAX_FK_ERROR
                and (not endpoint or abs(local[2] - lower) <= MAX_FK_ERROR))

    def confirm_tip(self, data, frame):
        name = self.tip_bottle(frame)
        if not name or not self.tip_clear(data, name, endpoint=True):
            raise BlockedMotion("Pipette did not reach the authorized open neck at the specified depth",
                                kind="insertion", bottle=name)
        return (self.tip_local(data, name)[0] * 1000).tolist()

    def confirm_grip(self, data, name):
        geom = self.grasps[name]
        distances = [mujoco.mj_geomDistance(self.model, data, geom, finger, .005, None) for finger in self.fingers]
        if len(distances) != 2 or any(abs(value) > PENETRATION_TOLERANCE for value in distances):
            raise BlockedMotion("Bilateral contact did not match the two grasp surfaces", kind="grasp",
                                object=name, finger_distance_mm=[value * 1000 for value in distances])
        return [value * 1000 for value in distances]

    def _permissions(self, data, frame):
        allowed = set()
        for module, dock in zip(MODULES, frame.seats, strict=True):
            if dock:
                allowed.add(tuple(sorted((self.model.geom(f"{module}_deck").id, self.model.geom(f"dock_{dock}").id))))
        module_positions = {module: data.body(module).xpos for module in MODULES}
        for name, bottle in self.bottles.items():
            module = MIX if name in SAMPLES else STOCK
            rack = self.model.geom(f"{module}_deck").id
            delta = self.bench_from_world @ (data.body(name).xpos - module_positions[module])
            slots = self.asset_positions[module]
            floor = slots[0][2]
            radius = lab.SAMPLE_RING_RADIUS_MM if module == MIX else lab.STOCK_RING_RADIUS_MM
            if (delta[2] >= floor - PENETRATION_TOLERANCE
                    and min(np.hypot(delta[0] - x, delta[1] - y) for x, y, _ in slots)
                    + bottle.body_diameter_mm * .0005 <= radius * .001):
                allowed.update(tuple(sorted((rack, self.model.geom(f"{name}_{part}").id)))
                               for part in ("body", "neck"))
        tip = self.tip_bottle(frame)
        if tip and self.tip_clear(data, tip):
            allowed.update(tuple(sorted((self.tip_geom, self.model.geom(f"{tip}_{part}").id)))
                           for part in ("body", "neck"))
        if frame.grip and frame.jaw < OPEN_JAW:
            offset = GRASP_TCP if frame.grip in MODULES else (0., 0., PICK_HEIGHT)
            delta = self.bench_from_world @ (data.site("R_tool").xpos - data.body(frame.grip).xpos)
            if np.linalg.norm(delta - offset) <= MAX_FK_ERROR:
                allowed.update(tuple(sorted((self.grasps[frame.grip], finger))) for finger in self.fingers)
        return allowed

    def _contacts(self, data, frame):
        allowed = self._permissions(data, frame)
        # Intentional fixed mount and seating tangencies are not clearance
        # margins. They remain subject to the original penetration checks.
        intended = set(self.base_mounts)
        for pair, (dock, module) in self.dock_payload_pairs.items():
            index = MODULES.index(module)
            if frame.seats[index] == dock:
                intended.add(pair)
            elif frame.held == module:
                x, y, z = np.subtract(np.subtract(frame.right, GRASP_TCP), self.spatial.seats[dock])
                if abs(x) <= MAX_FK_ERROR and abs(y) <= MAX_FK_ERROR and -MAX_FK_ERROR <= z <= .006:
                    intended.add(pair)
        smallest = CLEARANCE_CAP
        for contact in data.contact:
            pair = tuple(sorted((int(contact.geom1), int(contact.geom2))))
            if pair in allowed:
                continue
            if contact.dist < -PENETRATION_TOLERANCE:
                self._collision(pair, contact.dist, "MuJoCo contact")
            if pair not in intended:
                smallest = min(smallest, float(contact.dist))
        # Welded/mocap pairs and non-adjacent links need explicit distance checks.
        # Bounding spheres provide a conservative broad phase for the same pairs.
        first, second = self.near_pairs.T
        delta = data.geom_xpos[first] - data.geom_xpos[second]
        reach = self.model.geom_rbound[first] + self.model.geom_rbound[second] + CLEARANCE_CAP
        for index in np.flatnonzero(np.einsum("ij,ij->i", delta, delta) <= reach * reach):
            pair = (int(first[index]), int(second[index]))
            if pair in allowed:
                continue
            gap = float(mujoco.mj_geomDistance(self.model, data, *pair, CLEARANCE_CAP, None))
            if gap < -PENETRATION_TOLERANCE:
                self._collision(pair, gap, "MuJoCo explicit pair distance")
            if pair in intended:
                continue
            # The convex-distance routine can return zero on separated, long
            # coplanar boxes. These proxies share the bench rotation, so their
            # interval separation gives the exact box-to-box scoring distance.
            if abs(gap) <= 1e-8 and all(geom in self.bench_boxes for geom in pair):
                axes = np.abs(self.bench_from_world @ delta[index]) - self.model.geom_size[pair[0]] - self.model.geom_size[pair[1]]
                if np.any(axes > 0):
                    gap = float(np.linalg.norm(np.maximum(axes, 0.)))
            smallest = min(smallest, gap)
        return smallest * 1000

    def _collision(self, pair, gap, source):
        names = [self.names[index] for index in pair]
        raise BlockedMotion(f"Collision {names[0]} / {names[1]} ({gap * 1000:.3f} mm)", kind="collision",
                            pair=names, signed_distance_mm=gap * 1000, source=source)

    def check(self, frame):
        key = frame.geometry_key()
        if key not in self.check_cache:
            # Bound the cache even when an agent keeps a service alive across runs.
            if len(self.check_cache) >= 50000:
                self.check_cache.clear()
                self.q_cache.clear()
            try:
                self.check_cache[key] = self._check_uncached(frame)
            except BlockedMotion as error:
                self.check_cache[key] = error.evidence
        value = self.check_cache[key]
        if isinstance(value, dict):
            raise BlockedMotion(value["reason"], **{key: item for key, item in value.items() if key != "reason"})
        return value

    def _check_uncached(self, frame):
        xmin, xmax, ymin, ymax = TABLE_BOUNDS
        for module, position, dock in zip(MODULES, frame.positions, frame.seats, strict=True):
            if (dock is None and frame.held != module or dock is not None and
                    (frame.held == module or dock in self.scenario.blocked
                     or not self.spatial.docks[dock].accepts(module)
                     or np.linalg.norm(np.subtract(self.spatial.seats[dock], position)) > MAX_FK_ERROR)):
                raise BlockedMotion("Module support disagrees with its physical pose or Dock", kind="support",
                                    module=module, dock=dock)
            x, y, z = np.subtract(frame.right, GRASP_TCP) if frame.held == module else position
            if not (xmin <= x - .096 and x + .122 <= xmax and ymin <= y - .0575 and y + .0575 <= ymax
                    and z >= -PENETRATION_TOLERANCE):
                raise BlockedMotion(f"{module} envelope is outside the worktable", kind="envelope", module=module)
        if (not 0 <= frame.jaw <= OPEN_JAW or
                (frame.held is not None and
                 (frame.grip != frame.held or abs(frame.jaw - (CLOSED_JAW if frame.held in MODULES else VIAL_JAW)) > 1e-8))):
            raise BlockedMotion("Jaw and attachment state are inconsistent", kind="grasp")
        left, right = self.solve("L", frame.left), self.solve("R", frame.right)
        self.apply(self.data, frame, left, right)
        fk, angles, limits = [], [], []
        for side, q in (("L", left), ("R", right)):
            site = self.data.site(f"{side}_tool")
            fk.append(np.linalg.norm(site.xpos - self.world_position(frame.tcp(side))))
            angles.append(rotation_error_deg(site.xmat.reshape(3, 3), self.goals[side]))
            lower, upper = self.ranges[side]
            limits.append(np.min(np.minimum(q - lower, upper - q)))
        if (not np.isfinite((*fk, *angles, *limits)).all() or max(fk) > MAX_FK_ERROR
                or max(angles) > MAX_FK_ANGLE_DEG or min(limits) < -1e-8):
            raise BlockedMotion("Forward kinematics, tool orientation or joint margin failed", kind="fk",
                                fk_mm=float(max(fk) * 1000), angle_deg=float(max(angles)))
        clearance = self._contacts(self.data, frame)
        return CheckedSample(tuple(left), tuple(right), clearance, float(np.rad2deg(min(limits))),
                             float(max(fk) * 1000), float(max(angles)))

    def read_position(self, data, name):
        return from_xpose(data.body(name))
