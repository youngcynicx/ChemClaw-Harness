"""Independent sampled audit of applied MuJoCo positions and attachment transitions."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from hashlib import sha256
from math import acos, ceil, pi

import mujoco
import numpy as np


PENETRATION_M = .0001
POSE_TOL_M = .00001
POSE_ANGLE_RAD = pi / 180000.
QUERY_M = .04
CLOSE_QUERY_M = .003
TCP_STEP_M = .005
ARM_STEP_DEG = 12.
MAX_SUBDIVISIONS = 128
LINKS = ('base', 'shoulder', 'upperarm', 'forearm', 'wrist1', 'wrist2', 'wrist3')
BOX = int(mujoco.mjtGeom.mjGEOM_BOX)
CYLINDER = int(mujoco.mjtGeom.mjGEOM_CYLINDER)
MESH = int(mujoco.mjtGeom.mjGEOM_MESH)
PLANE = int(mujoco.mjtGeom.mjGEOM_PLANE)
FIXTURES = {'table', 'dock', 'station'}


@dataclass(frozen=True)
class Density:
    joint_deg: float = .375
    jaw_mm: float = .125
    object_mm: float = .5


@dataclass(frozen=True)
class State:
    t: float
    qpos: np.ndarray
    pos: np.ndarray
    quat: np.ndarray
    phase: str
    contacts: dict
    attachments: dict
    targets: dict
    volumes: dict
    mark: dict | None
    readback_digest: str | None

    @classmethod
    def read(cls, model, frame):
        qpos = np.asarray(frame['qpos'], dtype=float)
        pos = np.asarray(frame['mocap_pos'], dtype=float)
        quat = np.asarray(frame['mocap_quat'], dtype=float)
        t = float(frame['t_s'])
        if not model.nmocap:
            pos, quat = pos.reshape(0, 3), quat.reshape(0, 4)
        if (qpos.shape != (model.nq,) or pos.shape != (model.nmocap, 3)
                or quat.shape != (model.nmocap, 4) or not np.isfinite(t)
                or not all(np.isfinite(arr).all() for arr in (qpos, pos, quat))
                or not np.allclose(np.linalg.norm(quat, axis=1), 1., rtol=0., atol=1e-7)):
            raise ValueError('Incomplete or nonfinite applied state, or nonunit quaternion')
        phase = frame['phase']
        if not isinstance(phase, str) or not phase or t < 0.:
            raise ValueError('Malformed applied phase or time')
        volumes = frame.get('liquid_volume_uL', {})
        mark = frame.get('mark')
        if (not isinstance(volumes, dict) or any(type(value) is not int or value < 0 for value in volumes.values())
                or mark is not None and not isinstance(mark, dict)):
            raise ValueError('Invalid raw liquid evidence')
        digest = frame.get('body_readback_sha256')
        if digest is not None and (not isinstance(digest, str) or len(digest) != 64
                                   or any(c not in '0123456789abcdef' for c in digest)):
            raise ValueError('Malformed FK body readback digest')
        return cls(t, qpos, pos, quat, phase, frame.get('contacts', {}), frame.get('attachments', {}),
                   frame.get('tcp_targets', {}), volumes, mark, digest)


@dataclass(frozen=True)
class Collider:
    geom: int
    body: int
    name: str
    kind: str
    owner: str
    part: str
    link: int | None


def contact_family(a, b):
    moving_fixture = any(part.owner == 'clamp' and part.part == 'finger' for part in (a, b)) and a.owner != b.owner
    if a.body == b.body or a.kind in FIXTURES and b.kind in FIXTURES and not moving_fixture:
        return None
    if a.kind == b.kind == 'arm':
        if a.owner != b.owner:
            return 'arms_mutual'
        if a.link is not None and b.link is not None:
            return f'arm_{a.owner}_self' if abs(a.link - b.link) > 1 else None
        if a.link is not None or b.link is not None:
            link = a.link if a.link is not None else b.link
            return f'arm_{a.owner}_self' if link < len(LINKS) - 1 else None
        return f'arm_{a.owner}_self' if a.part == b.part == 'finger' else None
    return '_'.join(sorted((a.kind, b.kind)))


def cross_xyz(a, b):
    return np.stack((a[..., 1] * b[..., 2] - a[..., 2] * b[..., 1],
                     a[..., 2] * b[..., 0] - a[..., 0] * b[..., 2],
                     a[..., 0] * b[..., 1] - a[..., 1] * b[..., 0]), axis=-1)


def enclosing_box_separation(delta, ra, rb, half_a, half_b):
    """Batched lower bounds, with an exact overlap test for boxes."""
    from_axes = ra.transpose(0, 2, 1)
    to_axes = rb.transpose(0, 2, 1)
    cross = cross_xyz(from_axes[:, :, None, :], to_axes[:, None, :, :]).reshape(-1, 9, 3)
    axes = np.concatenate((from_axes, to_axes, cross), axis=1)
    magnitudes = np.linalg.norm(axes, axis=2)
    axes /= np.where(magnitudes > 1e-10, magnitudes, 1.)[:, :, None]
    lateral = np.abs(axes @ delta[:, :, None])[:, :, 0]
    projection_a = (np.abs(axes @ ra) @ half_a[:, :, None])[:, :, 0]
    projection_b = (np.abs(axes @ rb) @ half_b[:, :, None])[:, :, 0]
    return np.max(np.where(magnitudes > 1e-10, lateral - projection_a - projection_b, -np.inf), axis=1)


def cartesian_gap(lateral, axial):
    """Signed distance between coaxial-axis extrusions of disjoint or intersecting footprints."""
    return np.where((lateral > 0.) | (axial > 0.), np.hypot(np.maximum(lateral, 0.), np.maximum(axial, 0.)),
                    np.maximum(lateral, axial))


def quat_matrix(quat):
    matrix = np.empty(9)
    mujoco.mju_quat2Mat(matrix, np.asarray(quat, dtype=float))
    return matrix.reshape(3, 3)


def pose_match(first, second):
    """Match the raw geometric checkpoint across a pause without moving any entity."""
    for field in ('qpos', 'mocap_pos', 'mocap_quat'):
        a, b = np.asarray(first[field]), np.asarray(second[field])
        if a.shape != b.shape or not np.isfinite(a).all() or not np.isfinite(b).all():
            return False
        if field == 'mocap_quat' and a.size:
            if not np.allclose(np.abs(np.sum(a * b, axis=1)), 1., rtol=0., atol=1e-9):
                return False
        elif not np.allclose(a, b, rtol=0., atol=1e-8):
            return False
    return True


def join_at_checkpoint(prefix, continuation):
    """Retain the actual pre-interruption contact context at a matching seam."""
    if not prefix or not continuation or not pose_match(prefix[-1], continuation[0]):
        raise ValueError('Cannot join trajectories with different mechanical checkpoints')
    start, resumed = prefix[-1], continuation[0]
    for key in ('attachments', 'liquid_volume_uL'):
        if start.get(key) != resumed.get(key):
            raise ValueError(f'Recovery checkpoint differs in {key}')
    offset = start['t_s'] - resumed['t_s']
    return [*prefix, *({**frame, 't_s': frame['t_s'] + offset} for frame in continuation[1:])]


def pose_value(value):
    """Read a declared world pose, retained as both parts for transform checks."""
    if isinstance(value, dict):
        return np.asarray(value['xyz']), np.asarray(value['quat'])
    if len(value) == 2:
        return np.asarray(value[0]), np.asarray(value[1])
    return np.asarray(value)[:3], np.asarray(value)[3:]


def normalized_linear_quat(a, b, u):
    orient = np.where(np.sum(a * b, axis=-1, keepdims=True) < 0, -1., 1.)
    value = (1. - u) * a + u * orient * b
    return value / np.linalg.norm(value, axis=-1, keepdims=True)


def interpolated_contacts(a, b, u):
    """Preserve terminal context on entry and source context along a checked retreat."""
    if a.contacts == b.contacts:
        return a.contacts
    contacts = {**a.contacts, **b.contacts}
    for key in ('docks', 'slots', 'closed_caps', 'cap_slots', 'tip_slots'):
        if key in contacts:
            contacts[key] = {**a.contacts.get(key, {}), **b.contacts.get(key, {})}
    threads = a.contacts.get('thread'), b.contacts.get('thread')
    if all(threads) and all(threads[0].get(key) == threads[1].get(key) for key in ('vial_id', 'cap_id')):
        contacts['thread'] = {**threads[1], **{key: (1. - u) * threads[0][key] + u * threads[1][key]
                                               for key in ('lift_m', 'turn_rad')}}
    return contacts


def changed_contact_owners(previous, current):
    """Find the objects whose static pair allowances might have changed."""
    if previous is None:
        return set()
    old_phase, before, pre_links = previous
    phase, after, new_links = current
    if old_phase == phase and before == after and pre_links == new_links:
        return set()
    affected = set()
    for key in ('docks', 'slots', 'closed_caps', 'cap_slots', 'tip_slots', 'free_tips'):
        old, new = before.get(key, {}), after.get(key, {})
        if old != new:
            delta = {name for name in old.keys() | new.keys() if old.get(name) != new.get(name)}
            affected.update(delta)
            if key == 'closed_caps':
                for entry in (old, new):
                    affected.update(entry[name] for name in delta if name in entry)
    for key in ('clamp_vial', 'tip_vial', 'tip_socket'):
        if old_phase != phase or before.get(key) != after.get(key):
            affected.update(entry[key] for entry in (before, after) if entry.get(key))
    for key, names in (('thread', ('vial_id', 'cap_id')), ('grasp', ('entity_id',))):
        if old_phase != phase or before.get(key) != after.get(key):
            for region in (before.get(key) or {}, after.get(key) or {}):
                affected.update(region[name] for name in names if region.get(name))
    if pre_links != new_links:
        changed_links = {name for name in pre_links.keys() | new_links.keys() if pre_links.get(name) != new_links.get(name)}
        affected.update(changed_links)
        if any(name.startswith('TIP-') for name in changed_links):
            affected.update(entry['tip_vial'] for entry in (before, after) if entry.get('tip_vial'))
    return affected


class Observations:
    def __init__(self):
        self.issues = Counter()
        self.first = {}
        self.legal = Counter()
        self.minimum = {}
        self.interfaces = {}
        self.illegal = {}
        self.unresolved = {}
        self.original_gaps = []
        self.joint_margin_deg = None
        self.slide_margin_mm = None
        self.verified_fk_readbacks = 0

    def issue(self, name, index, **detail):
        self.issues[name] += 1
        self.first.setdefault(name, {'sample': index, **detail})

    @staticmethod
    def remember(container, key, record):
        if key not in container or record['gap_mm'] < container[key]['gap_mm']:
            container[key] = record

    def result(self, original, interpolated, density, collider_count, pair_count):
        return {
            'schema': 'chemclaw.trajectory.audit.v2',
            'status': 'failed' if self.issues or self.illegal or self.unresolved else 'passed',
            'original_samples': original,
            'interpolated_samples': interpolated,
            'density': {'joint_deg': density.joint_deg, 'jaw_mm': density.jaw_mm, 'object_mm': density.object_mm},
            'penetration_threshold_mm': PENETRATION_M * 1000,
            'query_clearance_mm': CLOSE_QUERY_M * 1000,
            'broad_phase': 'enclosing_aabb_and_obb_separation_bounds',
            'collider_count': collider_count,
            'pair_count': pair_count,
            'minimum_joint_limit_margin_deg': self.joint_margin_deg,
            'minimum_slide_limit_margin_mm': self.slide_margin_mm,
            'verified_fk_readbacks': self.verified_fk_readbacks,
            'continuity_or_limit_issues': dict(self.issues),
            'first_issue_indices': self.first,
            'critical_pair_minima': self.minimum,
            'interface_margins': self.interfaces,
            'max_illegal_penetration_mm': max((-r['gap_mm'] for r in self.illegal.values()), default=0.),
            'illegal_pairs': list(self.illegal.values()),
            'unresolved_pairs': list(self.unresolved.values()),
            'legal_contacts': [{'rule': rule, 'pair': [a, b], 'samples': count}
                               for (rule, a, b), count in sorted(self.legal.items())],
            'method': 'independent_joint_space_sampled_geometry',
        }


class TrajectoryAuditor:
    """Examine raw states with MuJoCo and geometry, independently of the motion planner."""

    def __init__(self, scene):
        self.scene, self.model = scene, scene.model
        self.data = mujoco.MjData(self.model)
        self.arm_q = np.concatenate([np.asarray(ids, dtype=int) for ids in scene.arm_qpos.values()])
        self.site_ids = {side: self.model.site(f'{side}_tool').id for side in scene.arm_qpos}
        self.tool_down = hasattr(scene, 'tool_lengths')
        self.mocaps = scene.mocaps
        self.mocap_names = {index: name for name, index in self.mocaps.items()}
        self.body_ids = {self.model.body(i).name: i for i in range(self.model.nbody)}
        model = self.model
        self.mocap_body_ids = np.flatnonzero(model.body_mocapid >= 0)
        self.mocap_body_ids = self.mocap_body_ids[np.argsort(model.body_mocapid[self.mocap_body_ids])]
        if any(kind not in (mujoco.mjtJoint.mjJNT_HINGE, mujoco.mjtJoint.mjJNT_SLIDE) for kind in model.jnt_type):
            raise ValueError('Audit currently requires hinge/slide arms and recorded mocap objects')
        self.slide_q = model.jnt_qposadr[model.jnt_type == mujoco.mjtJoint.mjJNT_SLIDE]
        self.hinge_q = model.jnt_qposadr[model.jnt_type == mujoco.mjtJoint.mjJNT_HINGE]
        self.limited_joints = np.flatnonzero(model.jnt_limited)
        self.geoms = []
        for idx in np.flatnonzero(model.geom_contype):
            i = int(idx)
            if model.geom_type[i] == PLANE:
                continue
            body = int(model.geom_bodyid[i])
            meta = scene.collision_class[i]
            name = model.geom(i).name or f'{model.body(body).name}/geom-{i}'
            link = next((k for k, part in enumerate(LINKS) if name == f"{meta['owner']}_{part}_link"), None)
            self.geoms.append(Collider(i, body, name, meta['kind'], meta['owner'], meta['part'], link))
        groups = defaultdict(list)
        for i, a in enumerate(self.geoms):
            for b in self.geoms[i + 1:]:
                family = contact_family(a, b)
                if family:
                    groups[tuple(sorted((a.body, b.body)))].append((a, b, family))
        self.pairs = [entry for group in groups.values() for entry in group]
        self.body_pair_a = np.asarray([pair[0] for pair in groups], dtype=int)
        self.body_pair_b = np.asarray([pair[1] for pair in groups], dtype=int)
        cuts = np.r_[0, np.cumsum([len(group) for group in groups.values()])]
        self.body_pair_indices = tuple(np.arange(l, r, dtype=int) for l, r in zip(cuts, cuts[1:]))
        self.ai = np.asarray([a.geom for a, _, _ in self.pairs], dtype=int)
        self.bi = np.asarray([b.geom for _, b, _ in self.pairs], dtype=int)
        self.abody = model.geom_bodyid[self.ai]
        self.bbody = model.geom_bodyid[self.bi]
        lower = np.full((model.nbody, 3), np.inf)
        upper = np.full((model.nbody, 3), -np.inf)
        for geom in self.geoms:
            local = model.geom_aabb[geom.geom]
            r = quat_matrix(model.geom_quat[geom.geom])
            centre = model.geom_pos[geom.geom] + r @ local[:3]
            half = np.abs(r) @ local[3:]
            np.minimum(lower[geom.body], centre - half, out=lower[geom.body])
            np.maximum(upper[geom.body], centre + half, out=upper[geom.body])
        empty = ~np.isfinite(lower).all(axis=1)
        lower[empty], upper[empty] = 0., 0.
        self.body_local_centers = (lower + upper) / 2.
        self.body_local_half = (upper - lower) / 2.
        self.last_body_poses = None
        self.last_context = None
        self.sensitive_gaps = {}
        self.attachment_cache = {}
        self.mesh_projections = {}
        self.pin_locations = {}
        standard = getattr(scene, 'standard', None)
        if standard:
            dock = standard['dock']
            self.pin_offsets = np.asarray(dock['pin_centers_mm'], dtype=float) * .001
            self.carrier_half_xy = np.asarray(dock['size_mm'][:2], dtype=float) * .0005
            self.dock_seat_z = dock['size_mm'][2] * .001
            self.pin_height = dock['pin_height_mm'] * .001
            self.pin_radius = dock['pin_diameter_mm'] * .0005
            self.pin_chamfer = dock['pin_chamfer_mm'] * .001
            carrier = standard['carrier']
            self.socket_depth = carrier['socket_depth_mm'] * .001
            self.round_socket_radius = carrier['round_socket_mm'] * .0005
            self.slot_half = np.asarray(carrier['slotted_socket_mm']) * .0005
            for dock_id in scene.docks:
                seat, quat = pose_value(scene.dock_pose(dock_id))
                offsets = quat_matrix(quat) @ np.column_stack((self.pin_offsets, np.zeros(2))).T
                self.pin_locations[dock_id] = seat + offsets.T
            self.pin_modules = tuple(scene.modules)
            self.pin_module_ids = np.asarray([self.body_ids[module] for module in self.pin_modules])
        self.pin_cache = {}

    def arrangement(self, raw):
        """Validate support declarations, then order parents before their carried children."""
        if not isinstance(raw, dict):
            raise ValueError('Attachments must be a map')
        key = repr(raw)
        if key in self.attachment_cache:
            return self.attachment_cache[key]
        pending = {}
        for entity, spec in raw.items():
            anchor = spec['anchor_body']
            pos, quat = np.asarray(spec['relative_pos'], dtype=float), np.asarray(spec['relative_quat'], dtype=float)
            if (entity not in self.mocaps or anchor not in self.body_ids or anchor == entity or pos.shape != (3,)
                    or quat.shape != (4,) or not np.isfinite(pos).all() or not np.isfinite(quat).all()
                    or abs(np.linalg.norm(quat) - 1.) > 1e-7):
                raise ValueError(f'Invalid attachment {entity} -> {anchor}')
            # The right spindle carries objects. The left tool can only carry a tip.
            allowed = (anchor in ('R_flange_body', 'right_rotary_spindle') and not entity.startswith('TIP-')
                       or anchor == 'L_flange_body' and entity.startswith('TIP-')
                       or anchor.startswith('M') and entity.startswith('V-') and anchor in self.mocaps
                       or entity.startswith('CAP-') and anchor == f"V-{entity.removeprefix('CAP-')}" and anchor in self.mocaps)
            if not allowed:
                raise ValueError(f'Unsupported attachment {entity} -> {anchor}')
            pending[entity] = (self.mocaps[entity], anchor, self.body_ids[anchor], pos, quat)
        ordered = []
        while pending:
            ready = [entity for entity, row in pending.items() if row[1] not in pending]
            if not ready:
                raise ValueError('Attachment cycle')
            rows = [pending.pop(entity) for entity in ready]
            ordered.append((np.asarray([row[0] for row in rows]),
                            np.asarray([row[2] for row in rows]),
                            np.asarray([self.body_ids[entity] for entity in ready]),
                            np.asarray([row[3] for row in rows]), np.asarray([row[4] for row in rows])))
        if len(self.attachment_cache) >= 32:
            self.attachment_cache.clear()
        self.attachment_cache[key] = ordered
        return ordered

    def moving_attachments(self, common, start, end):
        """Reconstruct the moving chains; exact stationary support poses can be reused."""
        moving = set()
        pending = dict(common)
        while pending:
            ready = [name for name, record in pending.items() if record['anchor_body'] not in pending]
            if not ready:
                raise ValueError('Attachment cycle at dense interpolation')
            for name in ready:
                anchor = pending.pop(name)['anchor_body']
                index = self.mocaps.get(anchor)
                if (index is None or anchor in moving or not np.array_equal(start.pos[index], end.pos[index])
                        or not np.array_equal(start.quat[index], end.quat[index])):
                    moving.add(name)
        return self.arrangement({name: spec for name, spec in common.items() if name in moving})

    def place(self, state, attachments, *, recompute):
        self.data.qpos[:] = state.qpos
        self.data.mocap_pos[:] = state.pos
        self.data.mocap_quat[:] = state.quat
        mujoco.mj_kinematics(self.model, self.data)
        error_m, error_rad = 0., 0.
        if not attachments:
            return error_m, error_rad
        positions, quaternions = self.data.xpos.copy(), self.data.xquat.copy()
        for index, parent, children, offsets, quats in attachments:
            parent_q = quaternions[parent]
            w, xyz = parent_q[:, :1], parent_q[:, 1:]
            tmp = 2. * cross_xyz(xyz, offsets)
            pos = positions[parent] + offsets + w * tmp + cross_xyz(xyz, tmp)
            combined_xyz = w * quats[:, 1:] + quats[:, :1] * xyz + cross_xyz(xyz, quats[:, 1:])
            combined_w = w * quats[:, :1] - np.sum(xyz * quats[:, 1:], axis=1, keepdims=True)
            quat = np.concatenate((combined_w, combined_xyz), axis=1)
            positions[children], quaternions[children] = pos, quat
            if recompute:
                self.data.mocap_pos[index], self.data.mocap_quat[index] = pos, quat
            else:
                error_m = max(error_m, float(np.linalg.norm(pos - state.pos[index], axis=1).max()))
                dot = float(np.abs(np.sum(quat * state.quat[index], axis=1)).min())
                error_rad = max(error_rad, 2. * acos(min(1., dot)))
        if recompute:
            mujoco.mj_kinematics(self.model, self.data)
        return error_m, error_rad

    def parallel_cylinders(self, indices, rotation):
        """Use exact circle/rectangle and circle/circle distances for parallel axial bodies."""
        types = self.model.geom_type
        size = self.model.geom_size
        first, second = self.ai[indices], self.bi[indices]
        first_cyl, second_cyl = types[first] == CYLINDER, types[second] == CYLINDER
        shape_pair = (first_cyl & ((types[second] == BOX) | second_cyl)) | (second_cyl & (types[first] == BOX))
        parallel = np.abs(np.sum(rotation[first, :, 2] * rotation[second, :, 2], axis=1)) >= 1. - 1e-13
        selected = shape_pair & parallel
        if not selected.any():
            return selected, np.zeros(0)
        cylinder = np.where(first_cyl[selected], first[selected], second[selected])
        other = np.where(first_cyl[selected], second[selected], first[selected])
        world_delta = self.data.geom_xpos[cylinder] - self.data.geom_xpos[other]
        delta = np.abs((rotation[other].transpose(0, 2, 1) @ world_delta[:, :, None])[:, :, 0])
        rect_delta = delta[:, :2] - size[other, :2]
        circle_box = (np.linalg.norm(np.maximum(rect_delta, 0.), axis=1)
                      + np.minimum(rect_delta.max(axis=1, initial=-np.inf), 0.) - size[cylinder, 0])
        circle_circle = np.linalg.norm(delta[:, :2], axis=1) - size[cylinder, 0] - size[other, 0]
        other_box = types[other] == BOX
        lateral = np.where(other_box, circle_box, circle_circle)
        axial = delta[:, 2] - size[cylinder, 1] - np.where(other_box, size[other, 2], size[other, 1])
        return selected, cartesian_gap(lateral, axial)

    def mesh_shape(self, geom):
        """Get actual compiled mesh data, not visual hulls or planner distances."""
        mesh = int(self.model.geom_dataid[geom])
        if mesh in self.mesh_projections:
            return self.mesh_projections[mesh]
        model = self.model
        vertex_start = int(model.mesh_vertadr[mesh])
        vertices = model.mesh_vert[vertex_start:vertex_start + model.mesh_vertnum[mesh]].astype(float)
        poly_start = int(model.mesh_polyadr[mesh])
        polygon_ids = range(poly_start, poly_start + model.mesh_polynum[mesh])
        normals = model.mesh_polynormal[poly_start:poly_start + model.mesh_polynum[mesh]].astype(float)
        proposal_ids = []
        for polygon in polygon_ids:
            start = model.mesh_polyvertadr[polygon]
            proposal_ids.extend(model.mesh_polyvert[start:start + model.mesh_polyvertnum[polygon]])
        proposals = np.asarray(sorted(set(proposal_ids)), dtype=int)
        if proposals.size == 0 or proposals.min() < 0 or proposals.max() >= len(vertices):
            proposals = np.linspace(0, len(vertices) - 1, min(len(vertices), 128), dtype=int)
        result = vertices, vertices[proposals], normals
        self.mesh_projections[mesh] = result
        return result

    def mesh_clearance_witness(self, first, second, rotation):
        """Find a separating normal and certify it on every compiled mesh vertex."""
        if self.model.geom_type[first] != MESH or self.model.geom_type[second] != MESH:
            return 0.
        verts_a, proxy_a, normals_a = self.mesh_shape(first)
        verts_b, proxy_b, normals_b = self.mesh_shape(second)
        delta = self.data.geom_xpos[first] - self.data.geom_xpos[second]
        ra, rb = rotation[first], rotation[second]
        for axis in (2, 0, 1):
            va = np.sum(verts_a * ra[axis], axis=1)
            vb = np.sum(verts_b * rb[axis], axis=1)
            gap = max(va.min() + delta[axis] - vb.max(), vb.min() - va.max() - delta[axis])
            if gap > 1e-8:
                return float(gap)
        axes = np.concatenate((normals_a @ ra.T, normals_b @ rb.T, delta[None, :]), axis=0)
        distances = np.linalg.norm(axes, axis=1)
        axes = axes[distances > 1e-10] / distances[distances > 1e-10, None]
        local_a, local_b = ra.T @ axes.T, rb.T @ axes.T
        shift = delta @ axes.T
        p_a, p_b = proxy_a @ local_a, proxy_b @ local_b
        estimates = np.maximum(p_a.min(axis=0) + shift - p_b.max(axis=0),
                               p_b.min(axis=0) - p_a.max(axis=0) - shift)
        # Maximum proxy clearance only proposes directions. Every returned bound
        # uses all vertices, so the test cannot miss a projecting part of either mesh.
        eligible = np.argsort(estimates[estimates > 1e-8])[::-1]
        valid = np.flatnonzero(estimates > 1e-8)[eligible]
        for idx in valid[:12]:
            va, vb = verts_a @ local_a[:, idx], verts_b @ local_b[:, idx]
            gap = max(va.min() + shift[idx] - vb.max(), vb.min() - va.max() - shift[idx])
            if gap > 1e-8:
                return float(gap)
        return 0.

    def gaps(self, state, *, application_sample):
        body_poses = np.concatenate((self.data.xpos, self.data.xquat), axis=1)
        context = (state.phase, state.contacts, state.attachments)
        affected = changed_contact_owners(self.last_context, context)
        self.last_context = context
        if self.last_body_poses is None:
            changed = np.ones(self.model.nbody, dtype=bool)
            self.last_body_poses = body_poses
        else:
            changed = np.any(np.abs(body_poses - self.last_body_poses) > 1e-10, axis=1)
            self.last_body_poses[changed] = body_poses[changed]
        for i in tuple(self.sensitive_gaps):
            if changed[self.abody[i]] or changed[self.bbody[i]]:
                del self.sensitive_gaps[i]
        if affected:
            for i, (gap, method) in self.sensitive_gaps.items():
                a, b, family = self.pairs[i]
                if a.owner in affected or b.owner in affected:
                    yield (a, b, family), gap, method
        if not changed.any():
            return
        body_rotation = self.data.xmat.reshape(-1, 3, 3)
        centres = self.data.xpos + (body_rotation @ self.body_local_centers[:, :, None])[:, :, 0]
        half = (np.abs(body_rotation) @ self.body_local_half[:, :, None])[:, :, 0]
        dirty = np.flatnonzero(changed[self.body_pair_a] | changed[self.body_pair_b])
        first, second = self.body_pair_a[dirty], self.body_pair_b[dirty]
        delta = (np.abs(centres[first] - centres[second]) - half[first] - half[second])
        near = dirty[np.sum(np.maximum(delta, 0.) ** 2, axis=1) < CLOSE_QUERY_M ** 2]
        if not near.size:
            return
        indices = np.concatenate([self.body_pair_indices[idx] for idx in near])
        rotation = self.data.geom_xmat.reshape(-1, 3, 3)
        local = self.model.geom_aabb
        centers = self.data.geom_xpos + (rotation @ local[:, :3, None])[:, :, 0]
        half = (np.abs(rotation) @ local[:, 3:, None])[:, :, 0]
        first, second = self.ai[indices], self.bi[indices]
        delta = np.abs(centers[first] - centers[second]) - half[first] - half[second]
        # Enclosing AABBs prove every pruned pair strictly clear by at least 3 mm.
        candidate = indices[np.sum(np.maximum(delta, 0.) ** 2, axis=1) < CLOSE_QUERY_M ** 2]
        exact, gaps = self.parallel_cylinders(candidate, rotation)
        for i, gap in zip(map(int, candidate[exact]), map(float, gaps), strict=True):
            if gap <= PENETRATION_M:
                self.sensitive_gaps[i] = gap, 'parallel_cylinder_exact'
            yield self.pairs[i], gap, 'parallel_cylinder_exact'
        other = candidate[~exact]
        first, second = self.ai[other], self.bi[other]
        box_a = self.model.geom_type[first] == BOX
        box_b = self.model.geom_type[second] == BOX
        bounds = enclosing_box_separation(centers[first] - centers[second], rotation[first], rotation[second],
                                          local[first, 3:], local[second, 3:])
        for i, a, b, gap, both_boxes in zip(map(int, other), first, second, map(float, bounds), box_a & box_b, strict=True):
            if both_boxes:
                method = 'box_sat'
            elif gap > 1e-8:
                method = 'enclosing_obb_lower_bound'
                # A tight original-sample clearance avoids adding near-contact
                # subdivisions solely because an enclosing box is loose.
                if application_sample and gap < CLOSE_QUERY_M:
                    measured = float(mujoco.mj_geomDistance(self.model, self.data, int(a), int(b), QUERY_M, None))
                    if measured > gap:
                        gap, method = measured, 'mujoco_signed_distance'
                    elif measured == 0.:
                        witness = self.mesh_clearance_witness(int(a), int(b), rotation)
                        if witness > gap:
                            gap, method = witness, 'mesh_vertex_projection_lower_bound'
            else:
                gap = float(mujoco.mj_geomDistance(self.model, self.data, int(a), int(b), QUERY_M, None))
                method = 'numeric_zero' if gap == 0. else 'mujoco_signed_distance'
                if gap == 0.:
                    gap = self.mesh_clearance_witness(int(a), int(b), rotation)
                    if gap > 0.:
                        method = 'mesh_vertex_projection_lower_bound'
            if gap <= PENETRATION_M:
                self.sensitive_gaps[i] = gap, method
            yield self.pairs[i], gap, method

    def specification(self, vial):
        spec = self.scene.bottle_spec(vial)
        if isinstance(spec, dict):
            return spec
        fields = ('body_diameter_mm', 'mouth_diameter_mm', 'wall_mm', 'glass_height_mm',
                  'cap_diameter_mm', 'cap_height_mm', 'cap_center_mm', 'bottom_mm')
        return {name: getattr(spec, name) for name in fields}

    def relative(self, parent, child):
        a, b = self.data.body(parent), self.data.body(child)
        r = a.xmat.reshape(3, 3)
        return r.T @ (b.xpos - a.xpos), r.T @ b.xmat.reshape(3, 3)

    def cap_permission(self, cap, vial, state):
        if vial.part != 'neck' or self.scene.cap_vials.get(cap.owner) != vial.owner:
            return None
        contacts = state.contacts
        thread = contacts.get('thread') or {}
        closed = contacts.get('closed_caps', {}).get(cap.owner) == vial.owner
        engaged = (thread.get('vial_id') == vial.owner and thread.get('cap_id') == cap.owner
                   and state.phase.startswith(('cap_', 'recover_')) and contacts.get('clamp_vial') == vial.owner)
        if not closed and not engaged:
            return None
        spec = self.specification(vial.owner)
        local, r = self.relative(vial.owner, cap.owner)
        radius = (spec['cap_diameter_mm'] - spec['mouth_diameter_mm']) * .0005 - spec['wall_mm'] * .001
        if radius - np.linalg.norm(local[:2]) < 0. or r[2, 2] < .99999:
            return None
        lift = float(local[2] - spec['cap_center_mm'] * .001)
        if closed and abs(lift) <= PENETRATION_M:
            return 'closed_lid_neck_proxy'
        if not engaged or abs(lift - float(thread['lift_m'])) > PENETRATION_M or lift < -PENETRATION_M:
            return None
        angle = float(thread['turn_rad'])
        expected_xy = np.array([np.cos(angle), np.sin(angle)])
        if np.linalg.norm(r[:2, 0] - expected_xy) > .01:
            return None
        return 'coaxial_lid_thread_proxy'

    def tip_permission(self, tool, vial, state):
        if (state.contacts.get('tip_vial') != vial.owner
                or any(owner == vial.owner for owner in state.contacts.get('closed_caps', {}).values())
                or not state.phase.startswith(('aspirate', 'dispense', 'mix', 'recover_'))):
            return None
        attached = [name for name, anchor in state.attachments.items() if anchor['anchor_body'] == 'L_flange_body']
        if len(attached) != 1 or tool.kind == 'tip' and tool.owner != attached[0]:
            return None
        spec = self.specification(vial.owner)
        geom = self.data.geom(tool.geom)
        bottle = self.data.body(vial.owner)
        inverse = bottle.xmat.reshape(3, 3).T
        offset = inverse @ (geom.xpos - bottle.xpos)
        axis = inverse @ geom.xmat.reshape(3, 3)[:, 2]
        radius, length = self.model.geom_size[tool.geom][:2]
        end_a, end_b = offset - length * axis, offset + length * axis
        end_radius = radius if self.model.geom_type[tool.geom] == mujoco.mjtGeom.mjGEOM_CAPSULE else 0.
        if abs(axis[2]) < .99999 or min(end_a[2], end_b[2]) - end_radius < spec['bottom_mm'] * .001:
            return None
        bore = (spec['mouth_diameter_mm'] * .5 - spec['wall_mm']) * .001
        if max(np.linalg.norm(end_a[:2]), np.linalg.norm(end_b[:2])) + radius > bore:
            return None
        return f'axial_pipette_{tool.part}_lumen_proxy'

    def tip_socket(self, nozzle, tip, state):
        mounted = state.attachments.get(tip.owner, {}).get('anchor_body') == 'L_flange_body'
        if not mounted and not (state.contacts.get('tip_socket') == tip.owner
                                and state.phase.startswith(('tip_mount', 'tip_eject'))):
            return None
        if tip.part != 'hub':
            return None
        axis = self.data.geom(tip.geom).xmat.reshape(3, 3)
        n = self.data.geom(nozzle.geom)
        hub = self.data.geom(tip.geom)
        local = axis.T @ (n.xpos - hub.xpos)
        lo = local[2] - self.model.geom_size[nozzle.geom, 1]
        overlap = self.model.geom_size[tip.geom, 1] - lo
        if (abs((axis.T @ n.xmat.reshape(3, 3))[2, 2]) >= .99999 and np.linalg.norm(local[:2]) <= PENETRATION_M
                and -PENETRATION_M <= overlap <= self.scene.tip_spec['socket_insertion_mm'] * .001 + PENETRATION_M):
            return 'coaxial_tip_socket_proxy'
        return None

    def rack_permission(self, vial, module, state):
        slot = state.contacts.get('slots', {}).get(vial.owner, {})
        if module.part != 'rack_floor' or vial.part != 'body' or slot.get('module_id') != module.owner:
            return None
        local, r = self.relative(module.owner, vial.owner)
        seat = np.asarray(self.scene.slot_offset(module.owner, slot['slot_id']), dtype=float)
        bore = self.scene.slot_bore_m(module.owner)
        radius = self.specification(vial.owner)['body_diameter_mm'] * .0005
        if (r[2, 2] >= .99999 and local[2] >= seat[2] - PENETRATION_M
                and np.linalg.norm(local[:2] - seat[:2]) + radius <= bore):
            return 'axial_vial_pocket_proxy'
        return None

    def permission(self, a, b, state, gap):
        contacts = state.contacts
        for first, second in ((a, b), (b, a)):
            if first.kind == 'cap' and second.kind == 'vial':
                rule = self.cap_permission(first, second, state)
                if rule:
                    return rule
            if (first.kind == 'tip' or first.kind == 'arm' and first.owner == 'L' and first.part == 'nozzle') and second.kind == 'vial':
                rule = self.tip_permission(first, second, state)
                if rule:
                    return rule
            if first.kind == 'vial' and second.kind == 'module':
                rule = self.rack_permission(first, second, state)
                if rule and gap >= -PENETRATION_M:
                    return rule
            if first.kind == 'arm' and first.owner == 'L' and first.part == 'nozzle' and second.kind == 'tip':
                rule = self.tip_socket(first, second, state)
                if rule:
                    return rule
            if gap < -PENETRATION_M:
                continue
            if first.kind == 'table' and second.kind == 'arm' and second.link == 0:
                return 'fr3_base_mount'
            if first.kind == 'dock' and second.kind == 'module' and contacts.get('docks', {}).get(second.owner) == first.owner:
                seat, _ = pose_value(self.scene.dock_pose(first.owner))
                if np.linalg.norm(self.data.body(second.owner).xpos - seat) <= PENETRATION_M:
                    return 'carrier_dock_seat'
            if first.kind == 'arm' and first.part == 'finger' and first.owner == 'R':
                grasp = contacts.get('grasp') or {}
                if grasp.get('arm') != 'R' or grasp.get('entity_id') != second.owner or grasp.get('affordance') != second.part:
                    continue
                if second.kind not in ('module', 'vial', 'cap'):
                    continue
                offset = np.asarray(self.scene.grasp_offset(second.owner, second.part))
                body = self.data.body(second.owner)
                ref = body.xpos + body.xmat.reshape(3, 3) @ offset
                if np.linalg.norm(self.data.site_xpos[self.site_ids['R']] - ref) <= PENETRATION_M:
                    return 'right_grasp_surface'
            if first.kind == 'station' and first.owner == 'clamp' and second.kind == 'vial':
                if contacts.get('clamp_vial') != second.owner and contacts.get('slots', {}).get(second.owner, {}).get('station_id') != 'clamp':
                    continue
                if first.part in ('finger', 'support') and second.part == 'body':
                    return 'clamp_vial_support'
            if first.kind == 'station' and second.kind in ('cap', 'tip'):
                seats = contacts.get(f'{second.kind}_slots', {})
                seat = seats.get(second.owner)
                if isinstance(seat, dict) and seat.get('station_id') == first.owner and first.part in ('support', 'plate', 'floor'):
                    target, _ = pose_value(self.scene.station_pose(first.owner, seat['slot_id']))
                    if second.kind == 'cap':
                        target = target + np.array((0., 0., self.specification(self.scene.cap_vials[second.owner])['cap_height_mm'] * .0005))
                    if np.linalg.norm(self.data.body(second.owner).xpos - target) <= PENETRATION_M:
                        return 'accessory_station_seat'
        return None

    def pin_margins(self, module):
        """Recheck the frozen round and slotted sockets from measured carrier pose."""
        body = self.data.body(module)
        matrix = body.xmat.reshape(3, 3)
        body_xy = self.scene.to_table(body.xpos)[:2]
        engagement = self.dock_seat_z + self.pin_height - self.scene.to_table(body.xpos)[2]
        if engagement <= 0.:
            return
        pin_radius = self.pin_radius - max(0., self.pin_chamfer - engagement)
        search_half = np.linalg.norm(self.carrier_half_xy) + np.linalg.norm(self.pin_offsets, axis=1).max() + pin_radius
        across = self.slot_half[0] - self.slot_half[1]
        for dock, positions in self.pin_locations.items():
            dock_xy = np.asarray(self.scene.docks[dock]['xy_mm']) * .001
            if np.linalg.norm(body_xy - dock_xy) > search_half:
                continue
            local = (positions - body.xpos) @ matrix
            for slot, xyz in enumerate(local):
                if np.any(np.abs(xyz[:2]) > self.carrier_half_xy + pin_radius):
                    continue
                circle = self.round_socket_radius - pin_radius - np.linalg.norm(xyz[:2] - self.pin_offsets[0])
                oblong = xyz[:2] - self.pin_offsets[1]
                oblong[0] = max(0., abs(oblong[0]) - across)
                slot_gap = self.slot_half[1] - pin_radius - np.linalg.norm(oblong)
                gap = min(max(circle, slot_gap), self.socket_depth - engagement)
                if matrix[2, 2] < .99999:
                    gap = min(gap, -engagement)
                gap = max(-engagement, gap)
                yield (f'{dock}/pin-{slot + 1}', f'{module}/underside'), float(gap)

    def sample(self, state, index, u, result):
        best = CLOSE_QUERY_M
        for (a, b, family), gap, method in self.gaps(state, application_sample=not u):
            if gap >= CLOSE_QUERY_M:
                continue
            if not np.isfinite(gap):
                result.issue('nonfinite_distance', index, pair=[a.name, b.name])
                continue
            names = (a.name, b.name)
            if gap <= PENETRATION_M and (rule := self.permission(a, b, state, gap)):
                if gap <= 1e-10:
                    result.legal[(rule, *names)] += 1
                continue
            best = min(best, gap)
            record = {'pair': list(names), 'gap_mm': gap * 1000., 'phase': state.phase, 'sample': index,
                      'fraction': u, 'time_s': state.t, 'distance_method': method}
            result.remember(result.minimum, family, record)
            if gap < -PENETRATION_M:
                result.remember(result.illegal, names, record)
            elif method == 'numeric_zero':
                result.remember(result.unresolved, names, record)
        if self.pin_locations:
            positions = self.data.xpos[self.pin_module_ids]
            quats = self.data.xquat[self.pin_module_ids]
            for module, pose in zip(self.pin_modules, np.concatenate((positions, quats), axis=1), strict=True):
                cached = self.pin_cache.get(module)
                if cached is not None and np.max(np.abs(cached - pose)) <= 1e-10:
                    continue
                self.pin_cache[module] = pose
                for pair, gap in self.pin_margins(module):
                    record = {'pair': list(pair), 'gap_mm': gap * 1000., 'phase': state.phase, 'sample': index,
                              'fraction': u, 'time_s': state.t, 'distance_method': 'dock_pin_socket_geometry'}
                    result.remember(result.interfaces, 'dock_pin_socket', record)
                    if gap < -PENETRATION_M:
                        result.remember(result.illegal, pair, record)
        if not u:
            result.original_gaps.append(best)

    def frame_checks(self, state, index, result):
        if state.readback_digest is not None:
            body_ids = self.mocap_body_ids
            digest = sha256(self.data.xpos[body_ids].astype('<f8', copy=False).tobytes())
            digest.update(self.data.xquat[body_ids].astype('<f8', copy=False).tobytes())
            digest.update(self.data.site_xpos.astype('<f8', copy=False).tobytes())
            if digest.hexdigest() == state.readback_digest:
                result.verified_fk_readbacks += 1
            else:
                result.issue('fk_readback_hash_mismatch', index)
        if self.tool_down:
            for side, site in self.site_ids.items():
                axis = self.data.site_xmat[site].reshape(3, 3)[:, 2]
                if np.linalg.norm(axis - (0., 0., -1.)) > POSE_ANGLE_RAD:
                    result.issue('tool_axis_readback', index, arm=side, actual=axis.tolist())
        for jid in self.limited_joints:
            value = state.qpos[self.model.jnt_qposadr[jid]]
            low, high = self.model.jnt_range[jid]
            margin = min(value - low, high - value)
            key, scale = (('slide_margin_mm', 1000.) if self.model.jnt_type[jid] == mujoco.mjtJoint.mjJNT_SLIDE
                          else ('joint_margin_deg', 180. / pi))
            cached = getattr(result, key)
            setattr(result, key, float(margin * scale if cached is None else min(cached, margin * scale)))
            if margin < -1e-8:
                result.issue('joint_limit', index, joint=self.model.joint(int(jid)).name)
        for side, target in state.targets.items():
            site = self.site_ids[side]
            xyz = np.asarray(target, dtype=float)
            if xyz.shape != (3,) or not np.isfinite(xyz).all():
                raise ValueError(f'Invalid TCP target for {side}')
            error = float(np.linalg.norm(self.data.site_xpos[site] - xyz))
            if error > POSE_TOL_M:
                result.issue('tcp_fk_error', index, arm=side, error_mm=error * 1000.)
        thread = state.contacts.get('thread')
        if thread and state.phase in ('cap_unscrew', 'cap_extraction', 'cap_thread_entry', 'cap_screw'):
            vial, cap = thread['vial_id'], thread['cap_id']
            spec = self.specification(vial)
            turn, lift = float(thread['turn_rad']), float(thread['lift_m'])
            local, axis = self.relative(vial, cap)
            clamp_pose, _ = pose_value(self.scene.station_pose('clamp', '1'))
            observed = local[2] - spec['cap_center_mm'] * .001
            reference = np.array([np.cos(turn), np.sin(turn)])
            outside = (not np.isfinite(turn) or not np.isfinite(lift) or turn < -.001
                       or turn > spec['thread_turn_rad'] + .001
                       or abs(lift - observed) > PENETRATION_M or axis[2, 2] < .99999
                       or np.linalg.norm(axis[:2, 0] - reference) > .01
                       or np.linalg.norm(local[:2]) > PENETRATION_M)
            if state.phase in ('cap_unscrew', 'cap_screw'):
                outside |= abs(lift - spec['thread_lift_m'] * turn / spec['thread_turn_rad']) > PENETRATION_M
            else:
                outside |= (abs(turn - spec['thread_turn_rad']) > .001
                            or lift < spec['thread_lift_m'] - PENETRATION_M)
            locked = (state.contacts.get('clamp_vial') == vial
                      and self.scene.cap_vials.get(cap) == vial
                      and np.linalg.norm(self.data.body(vial).xpos - clamp_pose) <= PENETRATION_M)
            if outside or not locked:
                result.issue('thread_fit_or_clamp_readback', index, vial=vial, cap=cap)

    def interval(self, a, b, tcp_a, tcp_b, index, result, density):
        delta = b.qpos - a.qpos
        arm = float(np.rad2deg(np.abs(delta[self.arm_q]).max(initial=0.)))
        joints = float(np.rad2deg(np.abs(delta[self.hinge_q]).max(initial=0.)))
        jaws = float(np.abs(delta[self.slide_q]).max(initial=0.)) * 1000.
        shifts = np.linalg.norm(b.pos - a.pos, axis=1)
        turns = np.rad2deg(2. * np.arccos(np.clip(np.abs(np.sum(a.quat * b.quat, axis=1)), 0., 1.)))
        tcp = float(np.linalg.norm(tcp_b - tcp_a, axis=1).max(initial=0.))
        if arm > ARM_STEP_DEG + 1e-7 or tcp > TCP_STEP_M + 1e-8:
            result.issue('raw_sample_spacing', index, joint_deg=arm, tcp_mm=tcp * 1000.)
        if b.t < a.t or b.t == a.t and (joints > 1e-7 or jaws > 1e-7 or np.any(shifts > POSE_TOL_M)):
            result.issue('trajectory_time', index, from_s=a.t, to_s=b.t)
        mark = b.mark or {}
        pump_events = {'aspirate': -1, 'mix_aspirate': -1, 'dispense': 1, 'mix_dispense': 1}
        if a.volumes != b.volumes or mark.get('kind') in pump_events:
            affected = {name for name in a.volumes.keys() | b.volumes.keys() if a.volumes.get(name) != b.volumes.get(name)}
            vial = mark.get('vial_id')
            direction = pump_events.get(mark.get('kind'), 0)
            volume = mark.get('volume_uL')
            tip = mark.get('tip_id')
            if (affected != {vial} or type(volume) is not int or volume <= 0 or direction == 0
                    or b.contacts.get('tip_vial') != vial
                    or b.attachments.get(tip, {}).get('anchor_body') != 'L_flange_body'
                    or b.volumes.get(vial, 0) - a.volumes.get(vial, 0) != direction * volume):
                result.issue('liquid_mark_mismatch', index, affected=sorted(affected))
        common = {name: spec for name, spec in a.attachments.items() if b.attachments.get(name) == spec}
        free_tips = b.contacts.get('free_tips', {})
        for k in np.flatnonzero((shifts > POSE_TOL_M) | (turns > np.rad2deg(POSE_ANGLE_RAD))):
            name = self.mocap_names.get(int(k))
            # An ejected tip may fall along a recorded waste chute, with separately checked geometry.
            dropping = name in free_tips and b.phase.startswith('tip_eject') and name in a.contacts.get('free_tips', {})
            if dropping:
                first, last = a.pos[k], b.pos[k]
                dropping = (first[2] >= last[2] and np.linalg.norm(first[:2] - last[:2]) <= POSE_TOL_M)
            if name not in common and not dropping:
                result.issue('unsupported_object_motion', index, entity=name, shift_mm=float(shifts[k] * 1000.))
        angles = float(turns.max(initial=0.))
        divisions = max(1, ceil(max(joints / density.joint_deg, jaws / density.jaw_mm,
                                    float(shifts.max(initial=0.)) * 1000. / density.object_mm,
                                    angles / density.joint_deg)))
        divisions = 1 << (divisions - 1).bit_length()
        if divisions > 1 and min(result.original_gaps[index:index + 2]) < .003:
            divisions *= 2
        if divisions > MAX_SUBDIVISIONS:
            result.issue('subdivision_bound', index, requested=divisions)
            divisions = MAX_SUBDIVISIONS
        attachments = self.moving_attachments(common, a, b) if divisions > 1 else []
        for part in range(1, divisions):
            u = part / divisions
            phase = b.phase if b.phase not in ('start', 'finish') else a.phase
            state = State(a.t + u * (b.t - a.t), a.qpos + u * delta, a.pos + u * (b.pos - a.pos),
                          normalized_linear_quat(a.quat, b.quat, u), phase,
                          interpolated_contacts(a, b, u), common, {}, a.volumes, None, None)
            self.place(state, attachments, recompute=True)
            self.sample(state, index, u, result)
        return divisions - 1

    def evaluate(self, frames, density=Density()):
        if min(density.joint_deg, density.jaw_mm, density.object_mm) <= 0.:
            raise ValueError('Audit densities must be positive')
        result = Observations()
        count, extra = 0, 0
        self.last_body_poses = None
        self.last_context = None
        self.sensitive_gaps.clear()
        self.pin_cache.clear()
        try:
            rows = frames['frames'] if isinstance(frames, dict) else frames
            states = [State.read(self.model, row) for row in rows]
            count = len(states)
            if not states:
                raise ValueError('Missing applied trajectory')
            tcp = []
            for index, state in enumerate(states):
                if not isinstance(state.contacts, dict) or not isinstance(state.targets, dict):
                    raise ValueError('Contact and target declarations must be maps')
                error_m, error_rad = self.place(state, self.arrangement(state.attachments), recompute=False)
                if error_m > POSE_TOL_M or error_rad > POSE_ANGLE_RAD:
                    result.issue('attachment_readback_error', index, error_mm=error_m * 1000., error_rad=error_rad)
                tcp.append(self.data.site_xpos[list(self.site_ids.values())].copy())
                self.frame_checks(state, index, result)
                self.sample(state, index, 0., result)
            for index, (a, b) in enumerate(zip(states, states[1:])):
                extra += self.interval(a, b, tcp[index], tcp[index + 1], index, result, density)
        except (AttributeError, KeyError, ValueError, TypeError, IndexError, OverflowError) as error:
            result.issue('malformed_trajectory_or_geometry', 0, detail=str(error))
        return result.result(count, extra, density, len(self.geoms), len(self.pairs))


def audit_trace(scene, frames, density=Density()):
    return TrajectoryAuditor(scene).evaluate(frames, density)
