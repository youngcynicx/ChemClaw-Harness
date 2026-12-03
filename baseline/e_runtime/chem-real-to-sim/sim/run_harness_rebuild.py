
"""Plan, verify and replay autonomous Dock selection and rack transfer in MuJoCo."""

import argparse
from collections import Counter
import json
from pathlib import Path
from queue import SimpleQueue
import time

import mujoco
import numpy as np

from harness_standard import GRASP_TCP, MODULE, MOTION, POCKET
from rebuild_motion import Frame, MAX_SAMPLE_DELTA, SAMPLE, compile_plan, distance
from rebuild_scene import OPEN_JAW, SCENARIOS, PlanningScene, stage_position
from replay import read_timeline
from run_mujoco import write_png
from scene import Workcell


def play_frame(scene, frame):
    scene.apply({**scene.home_q, "R": frame.q}, frame.module, frame.jaw)


def verify(scene, plan):
    """Replay the accepted keyframe sequence through the same scene before viewing."""
    start = Frame(scene.homes["R"], plan.start, scene.home_q["R"], OPEN_JAW)
    if plan.dock is None:
        play_frame(scene, start)
        return [start], {"checked_samples": 0, "motion_samples": 0}

    frames = [frame for _, phase in plan.phases for frame in phase]
    previous = start
    for frame in frames:
        q = scene.check("R", frame.tcp, frame.module, frame.jaw)
        if q is None or not np.allclose(q, frame.q, atol=1e-7, rtol=0):
            raise RuntimeError(f"Selected route failed replay checks: {scene.last_issue}")
        if (distance(previous.tcp, frame.tcp) > SAMPLE + 1e-7
                or np.max(np.abs(previous.q - frame.q)) > MAX_SAMPLE_DELTA + 1e-7):
            raise RuntimeError("Discontinuous selected route")
        previous = frame

    carry = dict(plan.phases)["carry"]
    if any(distance(frame.tcp - GRASP_TCP, frame.module) > 1e-7 for frame in carry):
        raise RuntimeError("Grasp offset changed during transport")
    seat_error = distance(scene.data.body(MODULE["id"]).xpos, scene.workcell.to_world(*plan.goal))
    if seat_error > 1e-7 or distance(frames[-1].q, start.q) > 1e-7 or frames[-1].jaw != OPEN_JAW:
        raise RuntimeError("Final seating or retreat is inconsistent with the selected plan")
    return frames, {
        "checked_samples": len(frames),
        "motion_samples": sum(distance(a.tcp, b.tcp) > 1e-7 for a, b in zip(frames, frames[1:])),
        "seating_error_mm": round(seat_error * 1000, 6),
    }


def mm(point):
    return np.round(point * 1000, 5).tolist()


def evaluate(scene, seed):
    plan = compile_plan(scene, stage_position(seed))
    frames, verification = verify(scene, plan)
    result = {
        "scenario": scene.scenario,
        "seed": seed,
        "status": "seated" if plan.dock else "rejected",
        "module": MODULE["id"],
        "uncapped_vial_pockets_zero_based": MODULE["uncapped_vial_pockets"],
        "start_bench_mm": mm(plan.start),
        "end_bench_mm": mm(frames[-1].module),
        "selected_dock": plan.dock,
        "candidates": plan.candidates,
        "checks": {**verification, "cartesian_sample_spacing_mm": MOTION["collision_sample_mm"]},
        "shared_pocket": {
            "index_zero_based": POCKET,
            "left_dispense_poses": ["L07", "L08", "L09"],
            "right_pick_poses": ["R12", "R13"],
            "tcp_bench_mm": {name: mm(xyz) for name, xyz in plan.operations.items()},
            "tcp_world_mm": {name: mm(scene.workcell.to_world(*xyz)) for name, xyz in plan.operations.items()},
        } if plan.dock else None,
    }
    return plan, frames, result


def sample_times(frames):
    increments = []
    for a, b in zip(frames, frames[1:]):
        increments.append(distance(a.tcp, b.tcp) / .15 + 40 * abs(b.jaw - a.jaw))
    return np.r_[0, np.cumsum(increments)]


def play(scene, frames):
    import glfw
    from mujoco import viewer

    keys = SimpleQueue()
    samples = sample_times(frames)
    now, paused = -.8, False
    play_frame(scene, frames[0])
    print("P pauses. R restarts. O switches the camera. Close the window to exit.", flush=True)
    with viewer.launch_passive(scene.model, scene.data, key_callback=keys.put,
                               show_left_ui=False, show_right_ui=False) as window:
        with window.lock():
            window.cam.type = mujoco.mjtCamera.mjCAMERA_FIXED
            window.cam.fixedcamid = scene.model.camera("overview").id
        previous = time.perf_counter()
        while window.is_running():
            while not keys.empty():
                key = keys.get_nowait()
                if key == glfw.KEY_P:
                    paused = not paused
                elif key == glfw.KEY_R:
                    now, paused = -.8, False
                elif key == glfw.KEY_O:
                    with window.lock():
                        ids = [scene.model.camera(name).id for name in ("overview", "rebuild_overhead")]
                        window.cam.type = mujoco.mjtCamera.mjCAMERA_FIXED
                        window.cam.fixedcamid = ids[int(window.cam.fixedcamid == ids[0])]
            tick = time.perf_counter()
            if not paused:
                now = min(samples[-1], now + tick - previous)
            previous = tick
            index = max(0, np.searchsorted(samples, now, side="right") - 1)
            with window.lock():
                play_frame(scene, frames[index])
            window.sync()
            time.sleep(.012)


def comparison(scene, frames, destination):
    panels = []
    with mujoco.Renderer(scene.model, height=640, width=634) as renderer:
        for frame in (frames[0], frames[-1]):
            play_frame(scene, frame)
            renderer.update_scene(scene.data, camera="rebuild_overhead")
            panels.append(renderer.render().copy())
    separator = np.full((640, 12, 3), (236, 236, 233), dtype=np.uint8)
    write_png(destination, np.concatenate((panels[0], separator, panels[1]), axis=1))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenario", choices=SCENARIOS, default="detour")
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--batch", type=int, metavar="N", help="evaluate N consecutive seeds from --seed")
    parser.add_argument("--report", type=Path, help="save the JSON planning evidence")
    parser.add_argument("--snapshot", type=Path, help="render a before/after PNG")
    parser.add_argument("--export-mjcf", type=Path, help="export a static model and inspection keyframes")
    parser.add_argument("--viewer", action="store_true")
    args = parser.parse_args()
    if args.seed < 0 or (args.batch is not None and args.batch < 1):
        parser.error("--seed must be nonnegative and --batch must be positive")

    scene = PlanningScene(Workcell(read_timeline()), args.scenario)
    plan, frames, result = evaluate(scene, args.seed)
    report = result
    if args.batch is not None:
        trials = [result]
        for seed in range(args.seed + 1, args.seed + args.batch):
            trials.append(evaluate(scene, seed)[2])
        report = {
            "scenario": args.scenario,
            "status_counts": dict(Counter(row["status"] for row in trials)),
            "selected_docks": dict(Counter(row["selected_dock"] for row in trials if row["selected_dock"])),
            "trials": trials,
        }
        print({key: report[key] for key in ("scenario", "status_counts", "selected_docks")}, flush=True)
    else:
        print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if args.snapshot:
        comparison(scene, frames, args.snapshot)
    if args.export_mjcf:
        states = [("staged", frames[0])]
        if plan.dock:
            carry = dict(plan.phases)["carry"]
            states.extend((("transport", carry[len(carry) // 2]), ("seated", frames[-1])))
        scene.export(args.export_mjcf, states)
    if args.viewer:
        play(scene, frames)


if __name__ == "__main__":
    main()
