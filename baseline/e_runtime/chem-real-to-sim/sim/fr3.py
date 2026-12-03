"""Load FAIRINO FR3 kinematics and meshes from the pinned vendor URDF."""

from dataclasses import dataclass
from math import acos, atan2, cos, pi, sin, sqrt
from pathlib import Path
import struct
import xml.etree.ElementTree as ET

import mujoco
import numpy as np

MODEL_DIR = Path(__file__).resolve().with_name("assets") / "fairino3_v6"
FLANGE_STANDOFF_M = .100
MIRROR_Y = np.diag((1, -1, 1))


def rotation_rpy(angles):
    roll, pitch, yaw = angles
    cr, sr = cos(roll), sin(roll)
    cp, sp = cos(pitch), sin(pitch)
    cy, sy = cos(yaw), sin(yaw)
    return np.array([
        [cy * cp, cy * sp * sr - sy * cr, cy * sp * cr + sy * sr],
        [sy * cp, sy * sp * sr + cy * cr, sy * sp * cr - cy * sr],
        [-sp, cp * sr, cp * cr],
    ])


def quaternion(matrix):
    quat = np.empty(4)
    mujoco.mju_mat2Quat(quat, np.ascontiguousarray(matrix).reshape(9))
    return quat


def origin(element):
    offset = element.find("origin")
    if offset is None:
        return np.zeros(3), np.eye(3)
    return (np.fromstring(offset.get("xyz", "0 0 0"), sep=" "),
            rotation_rpy(np.fromstring(offset.get("rpy", "0 0 0"), sep=" ")))


def mirror_stl(data):
    """Reflect mesh vertices and preserve outward triangle winding."""
    triangle_count, = struct.unpack_from("<I", data, 80)
    triangles = np.dtype([
        ("normal", "<f4", 3), ("vertex", "<f4", (3, 3)), ("attributes", "<u2"),
    ])
    if len(data) != 84 + triangle_count * triangles.itemsize:
        raise ValueError("Expected a complete binary STL")
    facets = np.frombuffer(data, dtype=triangles, offset=84).copy()
    facets["normal"][:, 1] *= -1
    facets["vertex"][:, :, 1] *= -1
    facets["vertex"][:, [1, 2], :] = facets["vertex"][:, [2, 1], :].copy()
    return data[:84] + facets.tobytes()


@dataclass(frozen=True)
class Joint:
    parent: str
    child: str
    position: np.ndarray
    rotation: np.ndarray
    axis: np.ndarray
    lower: float
    upper: float


class FR3:
    def __init__(self, directory=MODEL_DIR):
        if not (directory / "fairino3_v6.urdf").is_file():
            raise FileNotFoundError(f"Missing official FR3 model in {directory}")
        self.directory = directory
        root = ET.parse(directory / "fairino3_v6.urdf").getroot()
        self.links = {link.attrib["name"]: link for link in root.findall("link")}
        self.joints = []
        parent = "base_link"
        for index, joint in enumerate(root.findall("joint"), 1):
            if joint.attrib != {"name": f"j{index}", "type": "revolute"} or joint.find("parent").get("link") != parent:
                raise ValueError("Expected the official six-axis FR3 joint chain")
            child = joint.find("child").get("link")
            position, rotation = origin(joint)
            axis = np.fromstring(joint.find("axis").get("xyz"), sep=" ")
            limit = joint.find("limit")
            self.joints.append(Joint(parent, child, position, rotation, axis,
                                     float(limit.get("lower")), float(limit.get("upper"))))
            parent = child
        if len(self.joints) != 6 or len(self.links) != 7:
            raise ValueError("Expected six FR3 joints and seven links")
        self.lower = np.array([joint.lower for joint in self.joints])
        self.upper = np.array([joint.upper for joint in self.joints])

    def mesh_assets(self, variants):
        assets = {}
        for link_name, link in self.links.items():
            filename = Path(link.find("visual/geometry/mesh").get("filename")).name
            mesh = (self.directory / filename).read_bytes()
            for mirror in variants:
                assets[self.mesh_name(link_name, mirror) + ".stl"] = mirror_stl(mesh) if mirror else mesh
        return assets

    @staticmethod
    def mesh_name(link, mirror):
        return ("fr3_mirror_" if mirror else "fr3_standard_") + link

    def add_chain(self, node, world, side, base, yaw, mirror):
        reflection = MIRROR_Y if mirror else np.eye(3)
        mask = 1 if side == "R" else 2
        other_arm = 3 - mask
        shell = (.88, .86, .81, 1)
        joint_cover = (.68, .69, .67, 1)

        def add_link_geom(body, link, affinity):
            visual = self.links[link].find("visual")
            offset, face = origin(visual)
            color = joint_cover if link in ("base_link", "wrist3_link") else shell
            node(body, "geom", name=f"{side}_{link}", type="mesh", mesh=self.mesh_name(link, mirror),
                 pos=reflection @ offset, quat=quaternion(reflection @ face @ reflection), rgba=color,
                 contype=mask, conaffinity=affinity)

        body = node(world, "body", name=f"{side}_base", pos=base, quat=quaternion(rotation_rpy((0, 0, yaw))))
        add_link_geom(body, "base_link", other_arm)
        for index, joint in enumerate(self.joints, 1):
            position = reflection @ joint.position
            orientation = reflection @ joint.rotation @ reflection
            limits = (-joint.upper, -joint.lower) if mirror else (joint.lower, joint.upper)
            body = node(body, "body", name=f"{side}_{joint.child}_body", pos=position, quat=quaternion(orientation))
            # Reflection reverses rotation handedness; mirror controller angles are the negatives of stock angles.
            node(body, "joint", name=f"{side}_j{index}", axis=reflection @ joint.axis, range=limits)
            add_link_geom(body, joint.child, other_arm | 4)
        return node(body, "body", name=f"{side}_flange_body", pos=(0, 0, FLANGE_STANDOFF_M))

    def solve_tool_down(self, xyz, target_yaw, tool_length, mirror):
        """Solve an elbow-up, vertical-tool branch in one arm's base coordinates."""
        reflection = MIRROR_Y if mirror else np.eye(3)
        x, y, z = reflection @ xyz
        d1 = self.joints[1].position[2]
        a2 = -self.joints[2].position[0]
        a3 = -self.joints[3].position[0]
        d4 = self.joints[4].position[2]
        d5 = self.joints[5].position[2]
        radial_sq = x*x + y*y - d4*d4
        if radial_sq <= 0:
            raise ValueError(f"FR3 vertical tool target is inside the wrist-offset radius: {xyz}")
        radial = -sqrt(radial_sq)
        j1 = atan2(y, x) - atan2(-d4, radial)
        # j2 + j3 + j4 and j5 both equal -90 degrees in this branch.
        planar_x = -(radial + d5)
        planar_z = d1 - z - FLANGE_STANDOFF_M - tool_length
        cosine = (planar_x*planar_x + planar_z*planar_z - a2*a2 - a3*a3) / (2*a2*a3)
        if abs(cosine) > 1 + 1e-10:
            raise ValueError(f"FR3 vertical tool target is outside this reach branch: {xyz}")
        j3 = acos(np.clip(cosine, -1, 1))
        j2 = atan2(planar_z, planar_x) - atan2(a3*sin(j3), a2 + a3*cos(j3))
        j4 = -pi/2 - j2 - j3
        j5 = -pi/2
        yaw_frame = -target_yaw if mirror else target_yaw
        j6 = j1 + pi/2 - yaw_frame
        angles = (np.array((j1, j2, j3, j4, j5, j6)) - self.lower) % (2*pi) + self.lower
        if np.any(angles > self.upper + 1e-8):
            raise ValueError(f"FR3 vertical tool target exceeds joint limits at {xyz}: {np.rad2deg(angles)}")
        return -angles if mirror else angles

    def ranges(self, mirror):
        return (-self.upper, -self.lower) if mirror else (self.lower, self.upper)
