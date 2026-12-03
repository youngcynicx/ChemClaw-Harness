"""Definitions derived from the existing rack meshes, Dock and FR3 workcell."""

from math import pi

import numpy as np

import layout as lab
from harness_standard import CARRIER, GRASP_TCP, MODULE, POCKET, SEAT_Z, SPEC, vial_origins
from rebuild_scene import CLOSED_JAW, OPEN_JAW
from spatial_api import (ArmFrames, DockSpec, ModuleInstance, ModuleSpec, OperationSpec, Pose,
                         PositionStatus, Quality, SourcedPose, Vial, WorldState)

MIX = MODULE["id"]
STOCK = "stock_bottle_module"
ACTIVE = str(POCKET)
ACTIVE_VIAL = f"sample-{ACTIVE}"
DESTINATION = "1"
TRANSFER_UL = 100
PICK_HEIGHT = .016
INSERTION_DEPTH = .0031
TIP_RADIUS = .00155
TIP_LENGTH = .038
VIAL_JAW = lab.SAMPLE_BOTTLE.body_diameter_mm * .0005 - (.0065 - .0027)
DOWN = Pose(rotation=((1., 0., 0.), (0., -1., 0.), (0., 0., -1.)))


def tool_down(side, xyz):
    return Pose.yaw(pi / 2 if side == "L" else 0., xyz) @ DOWN


def vertical_target(side, xyz, approach, retreat, source, *, seated=True, quality=Quality.ESTIMATED):
    target = tool_down(side, xyz)
    x, y, z = xyz
    return OperationSpec(side, tool_down(side, (x, y, z + approach)), target,
                         tool_down(side, (x, y, z + retreat)), quality, source, seated)


def mixing_spec():
    floor_mm = CARRIER["height_mm"] + lab.SMALL_SEAT_MM
    slots = {str(i): Pose((x * .001, y * .001, floor_mm * .001))
             for i, (x, y) in enumerate(lab.SAMPLE_POCKETS_MM)}
    operations = {
        "carrier_grasp": vertical_target("R", GRASP_TCP, .089, .089, "standard_dock.json grasp_tcp_mm",
                                         seated=False, quality=Quality.KNOWN)
    }
    for name, pose in slots.items():
        x, y, z = pose.xyz
        for action in ("pick", "place"):
            operations[f"{action}:{name}"] = vertical_target(
                "R", (x, y, z + PICK_HEIGHT), .072, .072, "layout.py pocket and 16 mm simulated jaw height")
        mouth = z + lab.SAMPLE_BOTTLE.glass_height_mm * .001
        operations[f"dispense:{name}"] = vertical_target(
            "L", (x, y, mouth - INSERTION_DEPTH), .064, .068, "layout.py bottle neck and 3.1 mm nominal insertion")
    return ModuleSpec(MIX, "rack_2ml.stl", operations, slots, SPEC["interface"], vial_capacity_ul=2000)


def stock_spec():
    floor = lab.slot_floor("stock")
    slots = {name: Pose((x * .001, y * .001, floor)) for name, (x, y) in lab.STOCK_POCKETS_MM.items()}
    operations = {}
    for name, pose in slots.items():
        x, y, z = pose.xyz
        operations[f"aspirate:{name}"] = vertical_target(
            "L", (x, y, z + .030), .075, .075, "20 mL rack layout and nominal immersed height, liquid level unmeasured")
        operations[f"cap_grasp:{name}"] = vertical_target(
            "R", (x, y, z + lab.STOCK_BOTTLE.cap_center_mm * .001), .075, .075,
            "20 mL rack layout and estimated cap dimensions")
    return ModuleSpec(STOCK, "rack_20ml.stl", operations, slots, vial_capacity_ul=20000)


def from_xpose(frame):
    matrix = frame.xmat.reshape(3, 3)
    return Pose(frame.xpos, matrix)


def initial_world(workcell, start_dock="D0"):
    """Describe a specified starting layout and a virtually preloaded disposable tip."""
    bench = SourcedPose(Pose.yaw(workcell.bench_yaw, workcell.center), Quality.ESTIMATED,
                        "photo-based workcell and dual_arm_collision_calibration.json")
    workcell.apply(0)
    arms = {}
    for side in ("L", "R"):
        base = Pose.yaw(workcell.base_yaw[side], workcell.bases[side])
        arms[side] = ArmFrames(
            SourcedPose(base, Quality.KNOWN if side == "R" else Quality.ESTIMATED,
                        "MuJoCo world origin" if side == "R" else "dual_arm_collision_calibration.json"),
            SourcedPose(Pose((0, 0, workcell.tool_lengths[side])), Quality.ESTIMATED,
                        "draft flange-to-tip offset in dual_arm_collision_calibration.json"),
            SourcedPose(base.inverse() @ from_xpose(workcell.data.site(f"{side}_flange")),
                        Quality.KNOWN, "initial MuJoCo FK for the nominal arm"))
    docks = []
    for row in SPEC["workcell"]["docks"]:
        relative = Pose((*np.asarray(row["xy_mm"]) * .001, 0.))
        docks.append(DockSpec(
            row["id"], SPEC["interface"],
            SourcedPose(bench.pose @ relative, Quality.ESTIMATED, "standard_dock.json nominal workcell placement"),
            SourcedPose(Pose((0, 0, SEAT_Z)), Quality.KNOWN, "standard_dock.json plate thickness")))
    world = WorldState(bench, arms, (mixing_spec(), stock_spec()), docks, pipette_ul=TRANSFER_UL,
                       initially_empty_docks=(dock.id for dock in docks))
    world.register(ModuleInstance(
        STOCK, STOCK, SourcedPose(from_xpose(workcell.data.body(STOCK)), Quality.ESTIMATED, "photo-based fixed stock rack"),
        PositionStatus.VERIFIED_SIM, vials={name: Vial(f"stock-{name}", True, None)
                                          for name in ("A", "B", "spare_left_front", "spare_left_back")}))
    dock = world.docks[start_dock]
    pose = dock.world_from_dock.pose @ dock.dock_from_seat.pose
    world.register(ModuleInstance(
        MIX, MIX, SourcedPose(pose, Quality.ESTIMATED, f"{start_dock} initial nominal assembled simulation state"),
        PositionStatus.VERIFIED_SIM, start_dock, vials={
            str(index): Vial(f"sample-{index}", False, 0) for index in vial_origins()
        }))
    return world
