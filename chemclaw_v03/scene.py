"""Physical registry, 1200 mm tabletop and the pinned, offline FR3 model."""

from dataclasses import dataclass
from functools import lru_cache
from math import cos, pi, sin
from pathlib import Path
import sys
import xml.etree.ElementTree as ET

import mujoco
import numpy as np

from .configs import ROOT, load_layout, load_registry, read_config

FROZEN_SIM = ROOT / 'baseline/e_runtime/chem-real-to-sim/sim'
if str(FROZEN_SIM) not in sys.path:
    sys.path.insert(0, str(FROZEN_SIM))

from fr3 import rotation_rpy  # noqa: E402
from layout import BOTTLES  # noqa: E402
from replay import Timeline  # noqa: E402
from scene import (Workcell as FrozenWorkcell, add_cap, add_vial_body,
                   camera, node, yaw_quaternion)  # noqa: E402
from spatial_api import Pose  # noqa: E402

MM = .001
TABLE = 4
STATION = 8
MODULE = 16
VIAL = 32
CAP = 64
TIP = 128
DOCK = 256
ARM = {'L': 2, 'R': 1}
FIXED = TABLE | STATION | DOCK
MOVABLE = MODULE | VIAL | CAP | TIP
ALL = 3 | FIXED | MOVABLE
QUAT_IDENTITY = (1., 0., 0., 0.)
COLOURS = {
    'metal': (.65, .68, .70, 1), 'dark': (.20, .23, .25, 1),
    'plastic': (.90, .91, .89, 1), 'waste': (.53, .53, .46, .47),
    'stock': (.25, .50, .56, 1), 'work': (.51, .65, .54, 1),
    'reaction': (.68, .56, .37, 1), 'characterization': (.35, .51, .70, 1),
    'tip': (.94, .90, .71, 1), 'holder': (.81, .83, .84, 1),
}


@lru_cache(maxsize=1)
def _legacy():
    return FrozenWorkcell(Timeline((), 0., {}))


def _rotation(quat):
    matrix = np.empty(9)
    mujoco.mju_quat2Mat(matrix, np.asarray(quat, dtype=float))
    return matrix.reshape(3, 3)


def _compose(pose, xyz):
    origin, quat = pose
    return np.asarray(origin) + _rotation(quat) @ np.asarray(xyz), quat


def _place(data, index, pose):
    data.mocap_pos[index], data.mocap_quat[index] = pose


def _grid_offset(entry, slot):
    index = int(slot) - 1
    count = entry['slots']
    if not 0 <= index < count:
        raise ValueError(f'Station slot {slot} outside 1..{count}')
    if count == 1:
        return np.zeros(3)
    row, col = divmod(index, entry['cols'])
    dx, dy = entry['spacing_mm']
    return np.asarray(((col - (entry['cols'] - 1) / 2) * dx,
                       (row - (entry['rows'] - 1) / 2) * dy, 0.)) * MM


@dataclass(frozen=True)
class Placement:
    kind: str
    owner: str
    part: str


class Workcell:
    """One model and separate data instances for planning, execution and audit."""

    clamp_inner_face_m = .004

    def __init__(self, layout_id='grid'):
        self.layout = load_layout(layout_id)
        self.layout_id = self.layout['layout_id']
        self.registry = load_registry()
        self.vial_spec = self.registry['vial_specs']
        self.tip_spec = self.registry['tip']
        self.docks = self.layout['docks']
        self.stations = self.layout['stations']
        self.modules = self.registry['modules']
        self.cell = _legacy()
        self.tool_lengths = self.cell.tool_lengths
        self.ranges = {side: self.cell.fr3.ranges(self.cell.mirrored[side]) for side in ARM}
        self.yaw = self.cell.bench_yaw
        self.table_quat = tuple(yaw_quaternion(self.yaw))
        self.table_basis = rotation_rpy((0, 0, self.yaw))
        self.table_origin = self.cell.to_world(*np.asarray(self.layout['bench_legacy_from_table_xyz_mm']) * MM)
        self.world_from_bench_legacy = Pose.yaw(self.yaw, tuple(self.cell.center))
        self.bench_legacy_from_table_v03 = Pose.yaw(0., tuple(np.asarray(self.layout['bench_legacy_from_table_xyz_mm']) * MM))
        self.world_from_table_v03 = self.world_from_bench_legacy @ self.bench_legacy_from_table_v03
        self.standard_path = FROZEN_SIM / 'standard_dock.json'
        self.standard = read_config(self.standard_path)
        self.homes = {side: np.array(self.cell.points[f'{side}00']) for side in ARM}
        self.vial_origins = {
            vial: (module, str(index), spec['spec_id'])
            for module, spec in self.modules.items()
            for index, vial in enumerate(spec['vials'], 1) if vial is not None
        }
        self.vial_ids = tuple(self.vial_origins)
        self.cap_vials = {f'CAP-{vial[2:]}': vial for vial in self.vial_ids}
        self.tip_ids = tuple(f'TIP-{i:03}' for i in range(1, self.tip_spec['count'] + 1))
        self.entity_ids = (*self.modules, *self.vial_ids, *self.cap_vials, *self.tip_ids)
        self._parts = {}

        xml = ET.fromstring(self.cell.xml)
        xml.set('model', f'ChemClaw Harness v0.3 | {self.layout_id}')
        visual = xml.find('./visual/global')
        visual.set('offwidth', '1920')
        visual.set('offheight', '1080')
        asset = xml.find('asset')
        assets = dict(self.cell.mesh_assets)
        for name in ('standard_dock', 'standard_carrier'):
            filename = f'{name}.stl'
            assets[filename] = (FROZEN_SIM / 'assets/docking' / filename).read_bytes()
            node(asset, 'mesh', name=name, file=filename, scale=(MM, MM, MM))

        world = xml.find('worldbody')
        for body in tuple(world.findall('body')):
            if body.attrib['name'] not in ('L_base', 'R_base'):
                world.remove(body)
        self._arm_parts(world)
        table = self._table(world)
        self._docks(table)
        self._stations(table)
        self._modules(world)
        self._vials_and_caps(world)
        self._tips(world)
        ET.indent(xml)
        self.xml = ET.tostring(xml, encoding='unicode')
        self.mesh_assets = assets
        self.model = mujoco.MjModel.from_xml_string(self.xml, self.mesh_assets)
        self.arm_qpos = {
            side: np.array([int(self.model.joint(f'{side}_j{i}').qposadr[0]) for i in range(1, 7)])
            for side in ARM
        }
        self.jaw_qpos = {
            jaw: np.array([int(self.model.joint(f'{jaw}_slide_{sign}').qposadr[0]) for sign in (-1, 1)])
            for jaw in ('rotary', 'parallel')
        }
        self.spin_qpos = int(self.model.joint('right_spin').qposadr[0])
        self.mocaps = {name: int(self.model.body(name).mocapid[0]) for name in self.entity_ids}
        self.liquid_geoms = {vial: self.model.geom(f'{vial}__liquid').id for vial in self.vial_ids}
        self.collision_class = {
            self.model.geom(name).id: vars(part) for name, part in self._parts.items()
        }
        self.collision_geoms = tuple(self.collision_class)
        self.nozzle_geom = self.model.geom('L__nozzle').id
        self.names = tuple(self.model.geom(i).name for i in range(self.model.ngeom))

    def _part(self, parent, owner, part, kind, flag, *, colour=None, affinity=None, **geometry):
        name = f'{owner}__{part}'
        self._parts[name] = Placement(kind, owner, part)
        return node(parent, 'geom', name=name, rgba=colour or (0, 0, 0, 0), contype=flag,
                    conaffinity=(ALL ^ flag) if affinity is None else affinity, **geometry)

    def _arm_parts(self, world):
        for side, flag in ARM.items():
            base = world.find(f'body[@name="{side}_base"]')
            for body in base.iter('body'):
                geoms = body.findall('geom')
                for index, geom in enumerate(geoms):
                    body_name = body.get('name')
                    name = geom.get('name')
                    part = 'tool_body'
                    if name:
                        part = name.removeprefix(f'{side}_')
                    elif side == 'L' and body_name == 'L_flange_body' and index == len(geoms) - 1:
                        name, part = 'L__nozzle', 'nozzle'
                    elif body_name.startswith('rotary_finger_'):
                        name, part = f'R__finger_{body_name.rsplit("_", 1)[1]}', 'finger'
                    else:
                        name = f'{body_name}__tool_{index}'
                    self._parts[name] = Placement('arm', side, part)
                    geom.set('name', name)
                    geom.set('contype', str(flag))
                    geom.set('conaffinity', str(ALL ^ flag))

    def _table(self, world):
        table = node(world, 'body', name='table_v03', pos=self.table_origin, quat=self.table_quat)
        size = np.asarray(self.layout['table']['size_mm']) * MM
        if tuple(size) != (1.2, 1.2):
            raise ValueError('The approved v0.3 tabletop width and depth are both 1200 mm')
        thick = self.layout['table']['slab_thickness_mm'] * MM
        self._part(table, 'table_v03', 'surface', 'table', TABLE, type='box',
                   pos=(0, 0, -thick / 2), size=(*size / 2, thick / 2), colour=COLOURS['metal'])
        spacing = self.layout['table']['slot_spacing_mm'] * MM
        for y in np.arange(-.57, .571, spacing):
            node(table, 'geom', type='box', size=(.594, .0017, .00022), pos=(0, y, .0002), rgba=(.28, .30, .32, 1))
            node(table, 'geom', type='box', size=(.593, .0004, .00010), pos=(0, y + .0023, .0002), rgba=(.78, .79, .80, 1))
        leg = self.layout['table']['work_height_mm'] * MM - thick
        for x in (-.554, .554):
            for y in (-.554, .554):
                node(table, 'geom', type='box', pos=(x, y, -thick - leg / 2), size=(.024, .024, leg / 2), rgba=COLOURS['metal'])
        for y in (-.55, .55):
            node(table, 'geom', type='box', pos=(0, y, -thick - .021), size=(.579, .021, .021), rgba=COLOURS['dark'])
        camera(table, 'overview', (1.04, -1.70, 1.38), (0, 0, .20), (0, 0, 1), 43)
        camera(table, 'overhead', (0, 0, 2.22), (0, 0, 0), (0, 1, 0), 40)
        x, y, z = np.asarray(self.stations['clamp']['xyz_mm']) * MM
        camera(table, 'clamp', (x + .19, y - .35, z + .23), (x, y, z + .055), (0, 0, 1), 43)
        return table

    def _docks(self, table):
        size = np.asarray(self.standard['dock']['size_mm']) * MM
        for dock, config in self.docks.items():
            x, y = np.asarray(config['xy_mm']) * MM
            yaw = np.deg2rad(config.get('yaw_deg', 0))
            body = node(table, 'body', name=dock, pos=(x, y, 0), quat=yaw_quaternion(yaw))
            role = config['role']
            colour = {'operation': (.23, .42, .44, 1), 'storage': (.36, .39, .42, 1), 'buffer': (.28, .35, .52, 1)}[role]
            node(body, 'geom', type='mesh', mesh='standard_dock', rgba=colour)
            self._part(body, dock, 'seat', 'dock', DOCK, type='box', pos=(0, 0, size[2] / 2), size=size / 2)
        for obstacle in self.layout.get('obstacles', []):
            xyz = np.asarray(obstacle['xyz_mm']) * MM
            half = np.asarray(obstacle['size_mm']) * MM / 2
            xyz[2] += half[2]
            self._part(table, obstacle['id'], 'body', 'station', STATION,
                       type='box', pos=xyz, size=half, colour=(.63, .33, .22, 1))

    def _fixture_box(self, body, owner, part, xyz, size, colour):
        return self._part(body, owner, part, 'station', STATION, type='box', pos=xyz,
                          size=np.asarray(size) / 2, colour=colour)

    def _stations(self, table):
        for station, config in self.stations.items():
            x, y, support_z = np.asarray(config['xyz_mm']) * MM
            dims = np.asarray(config['size_mm']) * MM
            yaw = np.deg2rad(config.get('yaw_deg', 0))
            body = node(table, 'body', name=station, pos=(x, y, 0), quat=yaw_quaternion(yaw))
            if station == 'clamp':
                self._clamp(body, support_z)
            elif station == 'cap_parking':
                self._fixture_box(body, station, 'support', (0, 0, support_z / 2),
                                  (dims[0], dims[1], support_z), COLOURS['holder'])
                for slot in range(1, config['slots'] + 1):
                    u, v, _ = _grid_offset(config, slot)
                    node(body, 'geom', type='cylinder', size=(.0169, .00008), pos=(u, v, support_z + .00005), rgba=COLOURS['dark'])
            elif station == 'tip_rack':
                support = support_z
                self._fixture_box(body, station, 'support', (0, 0, support / 2),
                                  (dims[0], dims[1], support), COLOURS['holder'])
                self._walls(body, station, dims[:2], support, dims[2], (.81, .77, .48, .85))
            else:
                self._fixture_box(body, station, 'support', (0, 0, support_z / 2),
                                  (dims[0], dims[1], support_z), COLOURS['waste'])
                self._walls(body, station, dims[:2], support_z, dims[2], COLOURS['waste'])

    def _walls(self, body, owner, xy, low, high, colour):
        wall = .002
        for sign in (-1, 1):
            self._fixture_box(body, owner, f'wall_x_{sign}', (sign * (xy[0] - wall) / 2, 0, (low + high) / 2),
                              (wall, xy[1], high - low), colour)
            self._fixture_box(body, owner, f'wall_y_{sign}', (0, sign * (xy[1] - wall) / 2, (low + high) / 2),
                              (xy[0] - 2 * wall, wall, high - low), colour)

    def _clamp(self, body, support):
        dark, metal = COLOURS['dark'], COLOURS['metal']
        housing_top = support - .002
        self._fixture_box(body, 'clamp', 'body', (-.040, 0, housing_top / 2), (.100, .061, housing_top), dark)
        # Slender jaws leave the perpendicular RGI approach and V20 lid skirt clear.
        self._part(body, 'clamp', 'support', 'station', STATION, type='cylinder',
                   pos=(0, 0, support / 2), size=(.015, support / 2), colour=metal)
        for sign in (-1, 1):
            pad = node(body, 'body', name=f'parallel_finger_{sign}', pos=(0, sign * .007, support + .007))
            node(pad, 'joint', name=f'parallel_slide_{sign}', type='slide', axis=(0, sign, 0), range=(0, .025))
            self._fixture_box(pad, 'clamp', f'finger_carriage_{sign}', (-.022, 0, -.009), (.050, .005, .006), metal)
            self._fixture_box(pad, 'clamp', f'finger_stem_{sign}', (0, 0, -.004), (.006, .005, .012), metal)
            geom = self._fixture_box(pad, 'clamp', f'finger_{sign}', (0, 0, 0), (.006, .006, .008), metal)
            self._parts[geom.get('name')] = Placement('station', 'clamp', 'finger')

    def _modules(self, world):
        carrier = self.standard['carrier']
        width, depth, _ = self.standard['dock']['size_mm']
        for name, config in self.modules.items():
            body = self._entity_body(world, name)
            colour = COLOURS[config['role']]
            node(body, 'geom', type='mesh', mesh='standard_carrier', rgba=colour)
            self._part(body, name, 'carrier', 'module', MODULE, type='box',
                       pos=(0, 0, carrier['height_mm'] * MM / 2), size=np.asarray((width, depth, carrier['height_mm'])) * MM / 2)
            for part in ('tongue', 'stem', 'grip'):
                shape = carrier[part]
                self._part(body, name, part, 'module', MODULE, type='box',
                           pos=np.asarray(shape['center_mm']) * MM, size=np.asarray(shape['size_mm']) * MM / 2)
            pattern = self.registry['patterns'][config['pattern']]
            slab = np.asarray(pattern['plate_size_mm']) * MM
            z_bottom = carrier['height_mm'] * MM
            self._part(body, name, 'rack_floor', 'module', MODULE, type='box', pos=(0, 0, z_bottom + slab[2] / 2),
                       size=slab / 2, colour=COLOURS['plastic'])
            for index, (x, y, z) in pattern['slots_mm'].items():
                self._collar(body, name, index, np.asarray((x, y, z)) * MM, pattern)

    def _collar(self, body, name, index, xyz, pattern):
        inner = pattern['bore_radius_mm'] * MM
        height = pattern['collar_height_mm'] * MM
        width = .0014
        for sector in range(4):
            angle = 2 * pi * sector / 4
            x, y, z = xyz + np.asarray(((inner + width / 2) * cos(angle), (inner + width / 2) * sin(angle), height / 2))
            # These tangent blocks have a known inner bore and a conservative exterior.
            self._part(body, name, f'rack_collar_{index}_{sector}', 'module', MODULE,
                       type='box', pos=(x, y, z), size=(width / 2, inner + width / 2, height / 2),
                       quat=yaw_quaternion(angle), colour=COLOURS['holder'])

    def _entity_body(self, world, name):
        position, quat = self.pose({}, name)
        return node(world, 'body', name=name, mocap='true', pos=position, quat=quat)

    def _vials_and_caps(self, world):
        for name in self.vial_ids:
            spec = self.bottle_spec(name)
            bottle = BOTTLES['A' if spec['capacity_uL'] == 20000 else 'child']
            body = self._entity_body(world, name)
            add_vial_body(body, bottle)
            shoulder, mouth = (spec[key] * MM for key in ('shoulder_mm', 'glass_height_mm'))
            self._part(body, name, 'body', 'vial', VIAL, type='cylinder',
                       size=(spec['body_diameter_mm'] * MM / 2, shoulder / 2), pos=(0, 0, shoulder / 2))
            self._part(body, name, 'neck', 'vial', VIAL, type='cylinder',
                       size=(spec['mouth_diameter_mm'] * MM / 2, (mouth - shoulder) / 2), pos=(0, 0, (mouth + shoulder) / 2))
            radius = (spec['body_diameter_mm'] / 2 - spec['wall_mm']) * MM * .99
            node(body, 'geom', name=f'{name}__liquid', type='cylinder', size=(radius, .0001), rgba=(.14, .58, .66, 0))
        for cap, vial in self.cap_vials.items():
            spec = self.bottle_spec(vial)
            bottle = BOTTLES['A' if spec['capacity_uL'] == 20000 else 'child']
            body = self._entity_body(world, cap)
            add_cap(body, bottle, (0, 0, 0))
            self._part(body, cap, 'shell', 'cap', CAP, type='cylinder',
                       size=(spec['cap_diameter_mm'] * MM / 2, spec['cap_height_mm'] * MM / 2))

    def _tips(self, world):
        length = self.tip_spec['length_mm'] * MM
        shaft = self.tip_spec['shaft_radius_mm'] * MM
        hub = self.tip_spec['hub_radius_mm'] * MM
        height = self.tip_spec['hub_height_mm'] * MM
        for name in self.tip_ids:
            body = self._entity_body(world, name)
            self._part(body, name, 'shaft', 'tip', TIP, type='cylinder',
                       pos=(0, 0, (length - height) / 2), size=(shaft, (length - height) / 2), colour=COLOURS['tip'])
            self._part(body, name, 'hub', 'tip', TIP, type='cylinder',
                       pos=(0, 0, length - height / 2), size=(hub, height / 2), colour=(.89, .83, .61, 1))

    def to_world(self, xyz):
        return self.table_origin + self.table_basis @ np.asarray(xyz, dtype=float)

    def to_table(self, xyz):
        return self.table_basis.T @ (np.asarray(xyz, dtype=float) - self.table_origin)

    def solve(self, side, xyz):
        return self.cell.solve(side, np.asarray(xyz))

    def tcp(self, data, side):
        return data.site(f'{side}_tool').xpos.copy()

    def bottle_spec(self, vial_id):
        return self.vial_spec[self.vial_origins[vial_id][2]]

    def slot_offset(self, module_id, slot_id):
        pattern = self.registry['patterns'][self.modules[module_id]['pattern']]
        return np.asarray(pattern['slots_mm'][str(slot_id)]) * MM

    def slot_bore_m(self, module_id):
        return self.registry['patterns'][self.modules[module_id]['pattern']]['bore_radius_mm'] * MM

    def dock_pose(self, dock_id):
        dock = self.docks[dock_id]
        seat_z = self.standard['dock']['size_mm'][2] * MM
        return self.to_world((*np.asarray(dock['xy_mm']) * MM, seat_z)), tuple(yaw_quaternion(self.yaw + np.deg2rad(dock.get('yaw_deg', 0))))

    def station_pose(self, station, slot='1'):
        cfg = self.stations[station]
        yaw = self.yaw + np.deg2rad(cfg.get('yaw_deg', 0))
        origin = self.to_world(np.asarray(cfg['xyz_mm']) * MM)
        return _compose((origin, tuple(yaw_quaternion(yaw))), _grid_offset(cfg, slot))

    def local_offset(self, entity, affordance='grasp'):
        if entity in self.modules and affordance in ('grasp', 'module_grasp', 'grip'):
            return np.asarray(self.standard['module']['grasp_tcp_mm']) * MM
        if entity in self.cap_vials:
            return np.zeros(3)
        if entity in self.vial_ids:
            spec = self.bottle_spec(entity)
            if affordance in ('grasp', 'vial_grasp', 'body', 'neck'):
                return np.array((0., 0., spec['vial_grasp_z_m']))
            if affordance in ('cap', 'cap_grasp'):
                return np.array((0., 0., spec['cap_center_mm'] * MM))
            if affordance == 'mouth':
                return np.array((0., 0., spec['glass_height_mm'] * MM))
        if entity in self.tip_ids and affordance in ('tip', 'grasp', 'socket'):
            return np.zeros(3)
        raise ValueError(f'Unknown affordance {affordance} for {entity}')

    grasp_offset = local_offset

    def _location(self, world, entity):
        if entity in self.modules:
            return world.get('modules', {}).get(entity, {}).get('location', {'kind': 'dock', 'dock_id': self.layout['placements'][entity]})
        if entity in self.vial_ids:
            module, slot, _ = self.vial_origins[entity]
            return world.get('vials', {}).get(entity, {}).get('location', {'kind': 'slot', 'module_id': module, 'slot_id': slot})
        if entity in self.cap_vials:
            return world.get('caps', {}).get(entity, {}).get('location', {'kind': 'vial', 'vial_id': self.cap_vials[entity]})
        return world.get('tips', {}).get(entity, {}).get('location', {'kind': 'station', 'station_id': 'tip_rack', 'slot_id': str(int(entity[-3:]))})

    def pose(self, world, entity):
        location = self._location(world, entity)
        kind = location['kind']
        if kind == 'dock':
            return self.dock_pose(location['dock_id'])
        if kind == 'slot':
            return _compose(self.pose(world, location['module_id']), self.slot_offset(location['module_id'], location['slot_id']))
        if kind == 'vial':
            vial = location['vial_id']
            return _compose(self.pose(world, vial), self.local_offset(vial, 'cap'))
        if kind == 'station':
            support = self.station_pose(location['station_id'], location.get('slot_id', '1'))
            if entity in self.cap_vials:
                offset = self.bottle_spec(self.cap_vials[entity])['cap_height_mm'] * MM / 2
                return _compose(support, (0., 0., offset))
            return support
        checkpoint = world.get('motion_checkpoint') or {}
        if kind in ('held', 'attached', 'in_transit', 'unknown') and 'mocap_pos' in checkpoint and 'mocap_quat' in checkpoint:
            i = self.mocaps[entity]
            return np.array(checkpoint['mocap_pos'][i]), tuple(checkpoint['mocap_quat'][i])
        raise ValueError(f'No verified physical pose for {entity} at {location}')

    def position(self, world, entity):
        return self.pose(world, entity)[0]

    def _liquid_height(self, vial, volume):
        spec = self.bottle_spec(vial)
        radius = (spec['body_diameter_mm'] / 2 - spec['wall_mm']) * MM * .99
        return min(volume * 1e-9 / (pi * radius ** 2), (spec['shoulder_mm'] - spec['bottom_mm']) * MM)

    def liquid_surface(self, vial, volume):
        return self.bottle_spec(vial)['bottom_mm'] * MM + self._liquid_height(vial, volume)

    def update_liquids(self, world):
        for name, index in self.liquid_geoms.items():
            volume = world.get('vials', {}).get(name, {}).get('liquid', {}).get('volume_uL', 0)
            depth = max(self._liquid_height(name, volume), .0001)
            self.model.geom_size[index, 1] = depth / 2
            self.model.geom_pos[index, 2] = self.bottle_spec(name)['bottom_mm'] * MM + depth / 2
            self.model.geom_rgba[index, 3] = .72 if volume > 0 else 0

    def new_data(self, world):
        data = mujoco.MjData(self.model)
        for side, indices in self.arm_qpos.items():
            data.qpos[indices] = self.solve(side, self.homes[side])
        for indices in self.jaw_qpos.values():
            data.qpos[indices] = .018
        for name, index in self.mocaps.items():
            _place(data, index, self.pose(world, name))
        saved = world.get('motion_checkpoint') or {}
        for key in ('qpos', 'mocap_pos', 'mocap_quat'):
            if key in saved:
                target = getattr(data, key)
                value = np.asarray(saved[key], dtype=float)
                if target.shape != value.shape or not np.isfinite(value).all():
                    raise ValueError(f'Invalid saved motion field: {key}')
                target[:] = value
        mujoco.mj_forward(self.model, data)
        return data

    def describe(self, world=None):
        world = {} if world is None else world
        table = {**self.layout['table'], 'bounds_mm': [-600, 600, -600, 600], 'frame': 'table_v03'}
        docks = {
            name: {**config, 'id': name, 'size_mm': self.standard['dock']['size_mm'],
                   'xyz_mm': [*config['xy_mm'], 0], 'available': name not in self.layout['unavailable_docks']}
            for name, config in self.docks.items()
        }
        stations = {name: {**cfg, 'id': name, 'xy_mm': cfg['xyz_mm'][:2]} for name, cfg in self.stations.items()}
        bases = {side: {'id': side, 'xy_mm': (self.to_table(xyz)[:2] / MM).tolist()}
                 for side, xyz in self.cell.bases.items()}
        positions = {}
        evidence = {}
        checkpoint = world.get('motion_checkpoint') or {}
        for vial in self.vial_ids:
            if self._location(world, vial)['kind'] != 'unknown':
                xyz = checkpoint['mocap_pos'][self.mocaps[vial]] if 'mocap_pos' in checkpoint else self.position(world, vial)
                positions[vial] = (self.to_table(xyz) / MM).tolist()
                evidence[vial] = world.get('vials', {}).get(vial, {}).get('position_evidence', 'planned')
        return {
            'layout_id': self.layout_id, 'label': self.layout['label'], 'table': table, 'table_mm': table['size_mm'],
            'docks': docks, 'stations': stations, 'bases': bases, 'placements': self.layout['placements'],
            'patterns': self.registry['patterns'], 'modules': self.modules,
            'vial_positions_mm': positions, 'vial_position_evidence': evidence,
            'obstacles': self.layout.get('obstacles', []),
            'transforms': {
                'world_from_bench_legacy': self.world_from_bench_legacy.as_dict(),
                'bench_legacy_from_table_v03': self.bench_legacy_from_table_v03.as_dict(),
                'world_from_table_v03': self.world_from_table_v03.as_dict(),
            },
        }

    def export(self, directory):
        """Write a standalone MJCF and exact mesh bytes alongside it."""
        path = Path(directory)
        path.mkdir(parents=True, exist_ok=True)
        xml = ET.fromstring(self.xml)
        data = self.new_data({})
        keyframes = node(xml, 'keyframe')
        node(keyframes, 'key', name='initial_home', qpos=data.qpos)
        ET.indent(xml)
        (path / 'workcell.xml').write_text(ET.tostring(xml, encoding='unicode') + '\n', encoding='utf-8')
        for name, mesh in self.mesh_assets.items():
            (path / name).write_bytes(mesh)
        return path / 'workcell.xml'
