"""Compare controller pose/joint pairs with the MuJoCo flange frames."""

import json
from math import acos, degrees, isfinite
from pathlib import Path

import mujoco
import numpy as np

from fr3 import rotation_rpy
from replay import PROJECT, demo

SPIN_CAPTURE = PROJECT / "right_arm_small_spin_end_20261123_011420_170159.json"
POSE_ORDER = ["X", "Y", "Z", "RX", "RY", "RZ"]


def six_numbers(values, label):
    if not isinstance(values, list) or len(values) != 6 or not all(
        type(value) in (int, float) and isfinite(value) for value in values
    ):
        raise ValueError(f"{label} requires six finite numeric values")
    return np.array(values, dtype=float)


def rotation_error_deg(actual, expected):
    cosine = (np.trace(actual @ expected.T) - 1) / 2
    return degrees(acos(np.clip(cosine, -1, 1)))


def compare_flange(cell, code, side, joints, reference):
    angles = np.deg2rad(six_numbers(joints, f"{code} joints_deg"))
    lower, upper = cell.fr3.ranges(cell.mirrored[side])
    # A controller can report a wrapped angle for a joint whose range crosses +/-180 degrees.
    angles = (angles - lower) % (2*np.pi) + lower
    if np.any(angles > upper + 1e-5):
        raise ValueError(f"{code}: controller joint angles are outside the selected FR3 variant's limits")
    expected = six_numbers(reference, f"{code} flange pose")
    cell.data.qpos[cell.arm_qpos[side]] = angles
    mujoco.mj_kinematics(cell.model, cell.data)
    flange = cell.data.site(f"{side}_flange")
    to_base = cell.world_to_base[side]
    predicted = to_base @ (flange.xpos - cell.bases[side]) * 1000
    actual_rotation = to_base @ flange.xmat.reshape(3, 3)
    target_rotation = rotation_rpy(np.deg2rad(expected[3:]))
    return {
        "predicted_xyz_mm": predicted.tolist(),
        "recorded_xyz_mm": expected[:3].tolist(),
        "position_error_mm": float(np.linalg.norm(predicted - expected[:3])),
        "orientation_error_deg": rotation_error_deg(actual_rotation, target_rotation),
    }


def check_right_spin(cell):
    capture = json.loads(SPIN_CAPTURE.read_text(encoding="utf-8"))
    if capture.get("pose_order") != POSE_ORDER or capture.get("frames") != {"tool": 0, "workpiece": 0}:
        raise ValueError("Unexpected pose order or frames in the right-arm spin capture")
    endpoints = {}
    for phase in ("before_spin", "after_spin"):
        sample = capture[phase]
        endpoints[phase] = compare_flange(cell, phase, "R", sample["joints_deg"], sample["flange_mm_deg"])
    before, after = (endpoints[phase]["predicted_xyz_mm"][2] for phase in ("before_spin", "after_spin"))
    return {
        "source": SPIN_CAPTURE.name,
        "sample_count": len(endpoints),
        "endpoints": endpoints,
        "predicted_lift_mm": after - before,
        "recorded_lift_mm": capture["measured_lift_mm"],
    }


def check_teaching_points(cell, path: Path):
    """Validate the 46-point export and report actual joint-to-pose residuals."""
    document = json.loads(path.read_text(encoding="utf-8-sig"))
    if (not isinstance(document, dict) or document.get("format") != "fairino-teaching-points"
            or document.get("version") != 1 or document.get("pose_order") != POSE_ORDER):
        raise ValueError("Expected a version 1 export from project/export_teaching_points.py")
    points = document.get("points")
    if not isinstance(points, dict) or points.keys() != demo.POINT_LABELS.keys():
        present = points.keys() if isinstance(points, dict) else set()
        missing = sorted(demo.POINT_LABELS.keys() - present)
        extra = sorted(present - demo.POINT_LABELS.keys())
        raise ValueError(f"Teaching point inventory differs. Missing {missing}; extra {extra}")
    residuals = {}
    for code, label in demo.POINT_LABELS.items():
        row = points[code]
        side = code[0]
        if not isinstance(row, dict) or row.get("arm") != side or row.get("controller_name") != code + label:
            raise ValueError(f"{code}: arm or controller name differs from the workflow")
        for field in ("tool_id", "workpiece_id"):
            if type(row.get(field)) is not int or row[field] != 0:
                raise ValueError(f"{code}: only {field}=0 can be compared directly to the flange")
        residuals[code] = compare_flange(cell, code, side, row.get("joints_deg"), row.get("tcp_mm_deg"))
    return {
        "source": path.name,
        "points": len(residuals),
        "max_position_error_mm": max(item["position_error_mm"] for item in residuals.values()),
        "max_orientation_error_deg": max(item["orientation_error_deg"] for item in residuals.values()),
        "residuals": residuals,
    }
