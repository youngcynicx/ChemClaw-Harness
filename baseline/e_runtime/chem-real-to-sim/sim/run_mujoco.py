"""Run the offline MuJoCo replay of the ChemClaw dual-arm workcell."""

import argparse
from dataclasses import asdict
import json
import math
from pathlib import Path
from queue import SimpleQueue
import struct
import time
import zlib

import mujoco
import numpy as np

import layout as lab

from replay import RUN_INDEX, Timeline, check_workflow, demo, read_timeline
from fr3 import rotation_rpy
from scene import CAD_FILES, WORKCELL_MESHES, Workcell
from validation import check_right_spin, check_teaching_points, rotation_error_deg


def verify(cell: Workcell, timeline: Timeline):
    workflow = check_workflow()
    real_spin = check_right_spin(cell)
    if any(item["position_error_mm"] > .1 or item["orientation_error_deg"] > .01
           for item in real_spin["endpoints"].values()):
        raise RuntimeError("FR3 mirror flange frame disagrees with the two recorded right-arm samples")
    runs = json.loads(RUN_INDEX.read_text(encoding="utf-8"))["runs"]
    reference = next(run for run in runs if run["run_id"] == "RUN-0009")
    cap_motions = [
        {
            "step": item.step,
            "angle_deg": item.cap.angle_deg,
            "target_z_mm": item.action.delta_z,
            "observed_z_mm": item.cap.lift_mm,
        }
        for item in timeline.commands if item.cap is not None
    ]
    if len(cap_motions) != 5 or len(timeline.windows) != 4:
        raise RuntimeError("Expected the five cap motions and four parallel windows of RUN-0009")
    recorded_caps = [(item["rotation_deg"], item["right_base_delta_z_mm"]) for item in reference["measured_cap_motions"]]
    if [(item["angle_deg"], item["observed_z_mm"]) for item in cap_motions] != recorded_caps:
        raise RuntimeError("Cap motions disagree with the hardware run index")

    samples = set(np.linspace(0, timeline.duration, math.ceil(timeline.duration * 30) + 1))
    samples.update(time for command in timeline.commands for time in (command.start, command.end))
    minimum = (float("inf"), 0.0)
    max_error = max_angle_error = max_joint_step = 0.0
    min_joint_margin = float("inf")
    contacts = set()
    contact_frames = 0
    previous_q = None
    arm_ids = np.concatenate([cell.arm_qpos[side] for side in ("R", "L")])
    ranges = [cell.fr3.ranges(cell.mirrored[side]) for side in ("R", "L")]
    lower = np.concatenate([limit[0] for limit in ranges])
    upper = np.concatenate([limit[1] for limit in ranges])
    expected_rotation = {side: rotation_rpy((math.pi, 0, cell.tool_yaw[side])) for side in ("R", "L")}
    for sample in sorted(samples):
        right, left, state = cell.apply(sample)
        for side, expected in (("R", right), ("L", left)):
            site = cell.data.site(f"{side}_tool")
            error = np.linalg.norm(site.xpos - expected)
            if not math.isfinite(error):
                raise RuntimeError(f"{side} FK returned a non-finite tool position")
            max_error = max(max_error, error)
            max_angle_error = max(max_angle_error, rotation_error_deg(site.xmat.reshape(3, 3), expected_rotation[side]))
        angles = cell.data.qpos[arm_ids]
        min_joint_margin = min(min_joint_margin, float(np.min(np.minimum(angles - lower, upper - angles))))
        if previous_q is not None:
            max_joint_step = max(max_joint_step, float(np.max(np.abs(angles - previous_q))))
        previous_q = angles
        minimum = min(minimum, (cell.tool_clearance_mm(), sample))
        if cell.data.ncon:
            contact_frames += 1
        for contact in cell.data.contact:
            contacts.add(tuple(sorted((cell.model.geom(contact.geom1).name, cell.model.geom(contact.geom2).name))))
    # The vertical closed-form IK uses exact right angles. URDF uses rounded RPY angles.
    if max_error > 1e-5 or max_angle_error > .001:
        raise RuntimeError(f"FR3 FK does not reproduce the draft tool path ({max_error:g} m)")
    if min_joint_margin < -1e-8 or max_joint_step > math.pi:
        raise RuntimeError("Draft FR3 replay exceeds a nominal joint limit or jumps branches")
    if (state.bottles != {"A": "R02", "B": "R10", "child": "R21"}
            or not all(state.closed.values()) or any((state.rotary, state.parallel, state.tip, state.carried_ul))
            or state.tips != {"T1": "waste", "T2": "waste"}
            or state.aspirated_ul != reference["confirmed_aspirated_ul"]
            or state.dispensed_ul != workflow["dispensed_ul"]):
        raise RuntimeError("MuJoCo replay final process state disagrees with RUN-0009")
    if not np.array_equal(right, cell.points["R00"]) or not np.array_equal(left, cell.points["L00"]):
        raise RuntimeError("Arms did not return to their draft home poses")

    return {
        "mujoco_version": mujoco.__version__,
        "reference_run": reference["run_id"],
        "run_duration_including_setup_s": reference["duration_s"],
        "replay_duration_from_S1_s": round(timeline.duration, 6),
        "workflow": workflow,
        "parallel_windows_s": timeline.windows,
        "cap_motions": cap_motions,
        "right_arm_recorded_flange_check": real_spin,
        "end_state": asdict(state),
        "workcell_layout": {
            "reference": "annotated site photo and 实机流程视频.mp4",
            "central_modules": {
                "front_mother_liquid": {
                    "bottle": "20ml",
                    "center_m": lab.STOCK_RACK_CENTER,
                    "pockets": len(lab.STOCK_POCKETS_MM),
                },
                "rear_uncapped_mixing": {
                    "bottle": "2ml",
                    "center_m": lab.MIXING_RACK_CENTER,
                    "pockets": len(lab.SAMPLE_POCKETS_MM),
                    "receiver_m": lab.mixing_slot(lab.MIXING_ACTIVE_SLOT),
                    "dispense_pose": "L08",
                    "pickup_pose": "R13",
                },
            },
            "bottles": [
                {
                    "model": spec.name,
                    "body_diameter_mm": spec.body_diameter_mm,
                    "mouth_diameter_mm": spec.mouth_diameter_mm,
                    "capped_height_mm": spec.capped_height_mm,
                }
                for spec in (lab.STOCK_BOTTLE, lab.SAMPLE_BOTTLE)
            ],
            "module_base_footprint_mm": [lab.BASE_WIDTH_MM, lab.BASE_DEPTH_MM],
            "module_base_height_mm": lab.BASE_HEIGHT_MM,
            "locator_centers_mm": lab.LOCATOR_CENTERS_MM,
            "locator_diameter_mm": lab.LOCATOR_DIAMETER_MM,
            "locator_depth_mm": lab.LOCATOR_DEPTH_MM,
            "custom_mesh_assets": WORKCELL_MESHES,
        },
        "draft_geometry": {
            "arm_model": "FAIRINO fairino3_v6 URDF, with reflected R arm",
            "arm_variants": {side: "mirrored" if flag else "standard" for side, flag in cell.mirrored.items()},
            "left_variant_has_measured_confirmation": False,
            "point_source": "46 draft poses anchored to the photo-based workcell layout",
            "left_base_in_right_mm_deg": cell.calibration.left_base_in_right_mm_deg,
            "tool_offsets_in_flange_mm": {
                "R": cell.calibration.right_tip_in_flange_mm,
                "L": cell.calibration.left_tip_in_flange_mm,
            },
            "stl_meshes": cell.model.nmesh,
            "fixture_stl_meshes": len(CAD_FILES),
            "trajectory_sample_count": len(samples),
            "max_tool_path_fk_error_mm": float(max_error * 1000),
            "max_tool_path_orientation_error_deg": max_angle_error,
            "minimum_nominal_joint_limit_margin_deg": math.degrees(min_joint_margin),
            "maximum_joint_increment_between_samples_deg": math.degrees(max_joint_step),
            "contact_screen": {
                "scope": "inter-arm FR3 link convex hulls and moving links against the tabletop",
                "frames_with_contacts": contact_frames,
                "geom_pairs": sorted(contacts),
            },
            "minimum_sampled_proxy_tool_clearance_mm": round(minimum[0], 3),
            "minimum_clearance_at_replay_s": round(float(minimum[1]), 6),
        },
    }


def write_snapshot(cell, path, now, camera):
    cell.apply(now)
    with mujoco.Renderer(cell.model, height=800, width=1280) as renderer:
        renderer.update_scene(cell.data, camera=camera)
        pixels = renderer.render()
    write_png(path, pixels)


def write_png(path, pixels):
    def chunk(name, data):
        return struct.pack("!I", len(data)) + name + data + struct.pack("!I", zlib.crc32(name + data))

    height, width, _ = pixels.shape
    header = struct.pack("!2I5B", width, height, 8, 2, 0, 0, 0)
    scanlines = b"".join(b"\x00" + row.tobytes() for row in pixels)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(scanlines))
                     + chunk(b"IEND", b""))


def play(cell, timeline, speed, now, camera):
    import glfw
    import mujoco.viewer

    cell.apply(now)
    keys = SimpleQueue()
    paused = False
    print(f"RUN-0009 / {timeline.duration:.1f} s / {speed:g}x. P pauses, R restarts. Close the window to exit.")
    with mujoco.viewer.launch_passive(cell.model, cell.data, key_callback=keys.put,
                                      show_left_ui=False, show_right_ui=False) as viewer:
        with viewer.lock():
            viewer.cam.type = mujoco.mjtCamera.mjCAMERA_FIXED
            viewer.cam.fixedcamid = cell.model.camera(camera).id
        previous = time.perf_counter()
        while viewer.is_running():
            while not keys.empty():
                key = keys.get_nowait()
                if key == glfw.KEY_P:
                    paused = not paused
                elif key == glfw.KEY_R:
                    now = 0
                    paused = False
            tick = time.perf_counter()
            if not paused:
                now = min(timeline.duration, now + (tick - previous) * speed)
            previous = tick
            with viewer.lock():
                cell.apply(now)
            viewer.sync()
            time.sleep(.012)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="verify the workflow, trace, and draft FK")
    parser.add_argument("--report-out", type=Path, help="write the --check results to JSON")
    parser.add_argument("--check-teaching-points", type=Path, help="check a full controller export against FR3 FK")
    parser.add_argument("--left-mirrored", action="store_true", help="choose a mirrored FR3 for the left arm")
    parser.add_argument("--snapshot", type=Path, help="render a 1280x800 PNG")
    parser.add_argument("--export-mjcf", type=Path, help="write the MJCF and STL assets to a directory")
    parser.add_argument("--viewer", action="store_true", help="open the interactive MuJoCo replay")
    parser.add_argument("--speed", type=float, default=6, help="playback speed (default: 6x)")
    parser.add_argument("--at", type=float, help="start time for the viewer or snapshot, in recorded seconds")
    parser.add_argument("--camera", choices=("overview", "overhead"), default="overview")
    args = parser.parse_args()

    timeline = read_timeline()
    if not math.isfinite(args.speed) or args.speed <= 0:
        parser.error("--speed must be positive and finite")
    if args.at is not None and not 0 <= args.at <= timeline.duration:
        parser.error(f"--at must lie in 0..{timeline.duration:.3f} s")
    cell = Workcell(timeline, left_mirrored=args.left_mirrored)
    if args.check or args.report_out or args.check_teaching_points or not any((args.viewer, args.snapshot, args.export_mjcf)):
        report = verify(cell, timeline)
        if args.check_teaching_points:
            report["teaching_point_check"] = check_teaching_points(cell, args.check_teaching_points)
        summary = json.dumps(report, indent=2, ensure_ascii=False) + "\n"
        if args.report_out:
            args.report_out.parent.mkdir(parents=True, exist_ok=True)
            args.report_out.write_text(summary, encoding="utf-8")
        print(summary, end="")
    if args.export_mjcf:
        cell.export(args.export_mjcf)
    if args.snapshot:
        write_snapshot(cell, args.snapshot, 18.2 if args.at is None else args.at, args.camera)
    if args.viewer:
        play(cell, timeline, args.speed, 0 if args.at is None else args.at, args.camera)


if __name__ == "__main__":
    main()
