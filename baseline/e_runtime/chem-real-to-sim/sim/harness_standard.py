"""Shared dimensions and coordinate transforms for the simulated Dock."""

import json
from pathlib import Path

import numpy as np

import layout as lab
from scene import draft_points

HERE = Path(__file__).resolve().parent
ASSETS = HERE / "assets" / "docking"
SPEC = json.loads(HERE.joinpath("standard_dock.json").read_text(encoding="utf-8"))
DOCK = SPEC["dock"]
CARRIER = SPEC["carrier"]
MODULE = SPEC["module"]
MOTION = SPEC["motion"]
FOOTPRINT = tuple(DOCK["size_mm"][:2])
SEAT_Z = DOCK["size_mm"][2] * .001
GRASP_TCP = np.array(MODULE["grasp_tcp_mm"]) * .001
POCKET = MODULE["active_pocket_index"]
POINTS = ("L07", "L08", "L09", "R12", "R13")
CRUISE = tuple(z * .001 for z in MOTION["cruise_heights_mm"])

if (tuple(FOOTPRINT) != (lab.BASE_WIDTH_MM, lab.BASE_DEPTH_MM)
        or DOCK["size_mm"][2] + CARRIER["height_mm"] != lab.BASE_HEIGHT_MM
        or MODULE["dock_yaw_deg"] != 0):
    raise ValueError("Dock spec must match the existing rack interface and vertical-tool planning frame")


def vial_origins():
    seat = CARRIER["height_mm"] + lab.SMALL_SEAT_MM
    return {index: (*lab.SAMPLE_POCKETS_MM[index], seat) for index in MODULE["uncapped_vial_pockets"]}


def module_boxes():
    """Center and full dimensions, both in mm, in the removable module frame."""
    height = CARRIER["height_mm"] + lab.SMALL_PLATE_HEIGHT_MM
    yield "deck", (0, 0, height / 2), (*FOOTPRINT, height)
    for name in ("tongue", "stem", "grip"):
        part = CARRIER[name]
        yield name, part["center_mm"], part["size_mm"]
    vial = lab.SAMPLE_BOTTLE
    diameter, height = vial.body_diameter_mm, vial.glass_height_mm
    for index, (x, y, z) in vial_origins().items():
        yield f"vial_{index}", (x, y, z + height / 2), (diameter, diameter, height)


def dock_pose(entry):
    return np.array((*np.array(entry["xy_mm"]) * .001, SEAT_Z))


def resolved_points(module_pose):
    """Generate both arms' operation points from one seated rack and one pocket."""
    reference = draft_points()
    pocket = np.array(lab.SAMPLE_POCKETS_MM[POCKET]) * .001
    return {
        name: module_pose + np.array((*pocket, reference[name][2] - SEAT_Z))
        for name in POINTS
    }
