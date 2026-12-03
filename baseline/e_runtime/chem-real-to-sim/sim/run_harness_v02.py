"""Run the offline D0/D1 comparison and replay verified MuJoCo trajectories."""

import argparse
from dataclasses import asdict
import json
from pathlib import Path
from queue import SimpleQueue
import shutil
import subprocess
import time

import mujoco
import numpy as np

from dynamic_skills import (compile_relocation, compile_skill, execute, held_dispense_probe, legacy_cruise_probe,
                            resolve_targets, target_errors)
from harness_v02_specs import ACTIVE, DESTINATION, MIX, STOCK, initial_world
from rebuild_motion import Infeasible
from rebuild_scene import PlanningScene
from regress_harness_v01 import ROOT, write_json
from replay import read_timeline
from run_mujoco import write_png
from scene import Workcell, draft_points
from skills_scene import Frame, SkillsScene
from spatial_api import Occupancy, SpatialError, StalePlan

FORMAT = "chemclaw-harness-v02-motion"


def trace_dict(segments):
    rows, offset = [], 0.
    for name, samples in segments:
        for clock, frame, checks in samples:
            rows.append({"t_s": offset + clock, "segment": name, **asdict(frame),
                         "q_left_rad": checks.q_left, "q_right_rad": checks.q_right})
        offset = rows[-1]["t_s"] + .30
    return {"format": FORMAT, "version": 1, "coordinates": "bench metres", "samples": rows}


def load_rows(trace):
    if trace["format"] != FORMAT or trace["version"] != 1:
        raise ValueError("Unsupported v0.2 trajectory format")
    return [
        (row["t_s"], Frame(**{name: row[name] for name in Frame.__dataclass_fields__}),
         row["q_left_rad"], row["q_right_rad"])
        for row in trace["samples"]
    ]


def apply_row(scene, row):
    _, frame, left, right = row
    scene.apply_frame(frame, left, right)


def capture(scene, trace, path, camera, sample=0):
    apply_row(scene, trace[sample])
    with mujoco.Renderer(scene.model, height=720, width=1152) as renderer:
        renderer.update_scene(scene.data, camera=camera)
        write_png(path, renderer.render())


def render_clip(scene, rows, path, ffmpeg, *, camera, switch=None):
    """Use an optional local encoder. JSON replay has no video dependency."""
    width, height, fps, speed = 960, 600, 16, 2.
    duration = rows[-1][0]
    ticks = np.clip(np.arange(-.5, duration / speed + .6, 1 / fps) * speed, 0., duration)
    indices = np.searchsorted([row[0] for row in rows], ticks, side="right") - 1
    source = [str(ffmpeg), "-hide_banner", "-loglevel", "error", "-y",
              "-f", "rawvideo", "-pixel_format", "rgb24", "-video_size", f"{width}x{height}",
              "-framerate", str(fps), "-i", "-", "-an", "-c:v", "libx264", "-crf", "21",
              "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(path)]
    with mujoco.Renderer(scene.model, height=height, width=width) as renderer:
        with subprocess.Popen(source, stdin=subprocess.PIPE, stderr=subprocess.PIPE) as process:
            try:
                for index in indices:
                    apply_row(scene, rows[index])
                    active_camera = switch[1] if switch and index >= switch[0] else camera
                    renderer.update_scene(scene.data, camera=active_camera)
                    process.stdin.write(renderer.render().tobytes())
            finally:
                process.stdin.close()
            error = process.stderr.read().decode("utf-8", errors="replace")
            if process.wait():
                raise RuntimeError(f"Replay video encoding failed: {error}")


def play(scene, trace, speed, camera):
    import glfw
    from mujoco import viewer

    keys = SimpleQueue()
    timestamps = [row[0] for row in trace]
    playhead, paused = 0., False
    cameras = list(dict.fromkeys((camera, "rebuild_overhead", "overview", "skill_D0", "skill_D1")))
    index = 0
    apply_row(scene, trace[0])
    print("P pause / R restart / O next camera / close to exit", flush=True)
    with viewer.launch_passive(scene.model, scene.data, key_callback=keys.put,
                               show_left_ui=False, show_right_ui=False) as window:
        with window.lock():
            window.cam.type = mujoco.mjtCamera.mjCAMERA_FIXED
            window.cam.fixedcamid = scene.model.camera(cameras[index]).id
        last = time.perf_counter()
        while window.is_running():
            while not keys.empty():
                key = keys.get_nowait()
                if key == glfw.KEY_P:
                    paused = not paused
                if key == glfw.KEY_R:
                    playhead, paused = 0., False
                if key == glfw.KEY_O:
                    index = (index + 1) % len(cameras)
                    with window.lock():
                        window.cam.fixedcamid = scene.model.camera(cameras[index]).id
            now = time.perf_counter()
            if not paused:
                playhead = min(timestamps[-1], playhead + (now - last) * speed)
            last = now
            row = np.searchsorted(timestamps, playhead, side="right") - 1
            with window.lock():
                apply_row(scene, trace[row])
            window.sync()
            time.sleep(.012)


def rejection(label, world, attempt, expected):
    before = world.snapshot()
    try:
        attempt()
    except (Infeasible, SpatialError) as error:
        if not isinstance(error, expected) or before != world.snapshot():
            raise
        return {"case": label, "status": "rejected", "error_type": type(error).__name__, "reason": str(error),
                "start_revision": before["revision"], "end_revision": world.stamp.revision,
                "world_state_unchanged": True}
    raise RuntimeError(f"Negative case {label} was unexpectedly accepted")


def run_comparison(cell, scene, output, *, render, ffmpeg):
    original = initial_world(cell)
    frozen = resolve_targets(original, "chain")
    source_world = original.snapshot()
    samples, report = execute(scene, original, compile_skill(scene, original))
    d0 = {"layout": "D0", "before": source_world, "after": original.snapshot(), "skill": report}
    trace_d0 = trace_dict((("dynamic_D0", samples),))

    fixed_world = initial_world(cell)
    _, fixed_d0 = execute(scene, fixed_world, compile_skill(scene, fixed_world, fixed=frozen))
    if d0["after"] != fixed_world.snapshot():
        raise RuntimeError("Frozen D0 and dynamically resolved D0 should yield the same nominal result")

    moved = initial_world(cell)
    old_motion = compile_skill(scene, moved)
    initial = moved.snapshot()
    legacy = PlanningScene(cell, "clear")
    carry, transfer = execute(scene, moved, compile_relocation(scene, legacy, moved, "D1"))
    seated = moved.snapshot()
    updated = resolve_targets(moved, "chain")
    failures = [
        rejection("stale_plan_after_D0_to_D1", moved, lambda: execute(scene, moved, old_motion), StalePlan),
        rejection("fixed_D0_targets_in_D1", moved,
                  lambda: compile_skill(scene, moved, fixed=frozen), Infeasible),
        rejection("dispense_while_R_holds_vial_D1", moved,
                  lambda: held_dispense_probe(scene, moved), Infeasible),
    ]
    if "collision" not in failures[-1]["reason"]:
        raise RuntimeError("The held-dispense negative control did not reach the collision check")
    blocked = initial_world(cell)
    blocked.set_dock_use("D1", Occupancy.BLOCKED, "test fixture occupies D1")
    failures.append(rejection("occupied_destination_D1", blocked,
                              lambda: compile_relocation(scene, legacy, blocked, "D1"), SpatialError))
    failures.append(rejection("occupied_vial_pocket", moved,
                              lambda: compile_skill(scene, moved, destination="4"), SpatialError))
    high_path_d0 = initial_world(cell)
    failures.append(rejection("v01_high_cruise_to_pick_D0", high_path_d0,
                              lambda: legacy_cruise_probe(scene, high_path_d0, f"pick:{ACTIVE}"), Infeasible))
    failures.append(rejection("v01_high_cruise_to_dispense_D1", moved,
                              lambda: legacy_cruise_probe(scene, moved, f"dispense:{ACTIVE}"), Infeasible))
    result_d1, skill_d1 = execute(scene, moved, compile_skill(scene, moved))
    d1 = {"layout": "D1", "before_relocation": initial, "after_relocation": seated,
          "after_skill": moved.snapshot(), "relocation": transfer, "skill": skill_d1}
    trace_d1 = trace_dict((("D0_to_D1", carry), ("dynamic_D1", result_d1)))
    comparison = {
        "control": "Freeze the v0.2 bench-frame D0 waypoints once and replay against each layout.",
        "legacy_reference": {"reference_run": "RUN-0009", "receiver_pocket": 7,
                             "bench_targets_m": {key: draft_points()[key] for key in ("L07", "L08", "L09", "R12", "R13")}},
        "cases": [
            {"layout": "D0", "targets": "frozen_D0", "status": fixed_d0["status"],
             "final_pocket": DESTINATION, "dispensed_ul": 100, "report": fixed_d0},
            {"layout": "D0", "targets": "dynamic", "status": report["status"], "final_pocket": DESTINATION,
             "dispensed_ul": 100},
            {"layout": "D1", "targets": "frozen_D0", "status": failures[1]["status"], "dispensed_ul": 0,
             "reason": failures[1]["reason"]},
            {"layout": "D1", "targets": "dynamic", "status": skill_d1["status"], "final_pocket": DESTINATION,
             "dispensed_ul": 100},
        ],
        "errors_mm": {name: target_errors(frozen[name], updated[name]) for name in frozen},
        "bench_targets_D0": {name: target.as_dict() for name, target in frozen.items()},
        "bench_targets_D1": {name: target.as_dict() for name, target in updated.items()},
        "world_targets_D1": {name: moved.resolve(MIX, name).as_dict() for name in updated},
        "base_targets_D1": {name: moved.resolve(MIX, name, f"base:{target.side}").as_dict()
                            for name, target in updated.items()},
        "mother_liquid_A_target_world": initial_world(cell).resolve(STOCK, "aspirate:A").as_dict(),
    }
    for name, value in (("D0", d0), ("D1", d1), ("D0_replay", trace_d0), ("D1_replay", trace_d1),
                        ("fixed_vs_dynamic", comparison), ("rejections", failures)):
        write_json(output / f"{name}.json", value)
    if render:
        rows_d0, rows_d1 = load_rows(trace_d0), load_rows(trace_d1)
        capture(scene, rows_d0, output / "D0_layout.png", "rebuild_overhead")
        capture(scene, rows_d1, output / "D1_layout.png", "rebuild_overhead", len(carry) - 1)
        midpoint = (np.asarray(carry[0][1].module) + carry[-1][1].module) / 2
        carry_row = min((i for i, (_, frame, _) in enumerate(carry) if frame.carrier_held),
                        key=lambda i: np.linalg.norm(np.subtract(carry[i][1].module[:2], midpoint[:2])))
        capture(scene, rows_d1, output / "D0_to_D1_carry.png", "overview", carry_row)
        for dock, rows, index_start, skill in (("D0", rows_d0, 0, report), ("D1", rows_d1, len(carry), skill_d1)):
            index = next(event["sample"] for event in skill["events"] if event["event"] == "virtual_dispense")
            capture(scene, rows, output / f"{dock}_dispense.png", f"skill_{dock}", index_start + index)
            if ffmpeg:
                render_clip(scene, rows, output / f"{dock}_replay.mp4", ffmpeg,
                            camera="rebuild_overhead" if dock == "D1" else "skill_D0",
                            switch=(len(carry), "skill_D1") if dock == "D1" else None)
    summary = {
        "mujoco_version": mujoco.__version__, "numpy_version": np.__version__, "status": "verified_sim",
        "start_pocket_zero_based": ACTIVE, "buffer_pocket_zero_based": "0", "end_pocket_zero_based": DESTINATION,
        "D0_skill_samples": report["checked_samples"], "D0_to_D1_samples": transfer["checked_samples"],
        "D1_skill_samples": skill_d1["checked_samples"], "rejected_cases": len(failures),
        "snapshots_rendered": render, "mp4_rendered": bool(ffmpeg and render),
    }
    write_json(output / "summary.json", summary)
    return trace_d1, summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / "evidence" / "dynamic")
    parser.add_argument("--replay", type=Path, help="open an existing trajectory with --viewer")
    parser.add_argument("--no-render", action="store_true", help="run validation without opening an OpenGL context")
    parser.add_argument("--ffmpeg", type=Path, help="optional path to a local FFmpeg encoder for MP4")
    parser.add_argument("--viewer", action="store_true", help="play the D1 trace or the file passed to --replay")
    parser.add_argument("--speed", type=float, default=1.5, help="interactive viewer speed")
    parser.add_argument("--camera", default="rebuild_overhead",
                        choices=("overview", "rebuild_overhead", "skill_D0", "skill_D1"))
    args = parser.parse_args()
    if not np.isfinite(args.speed) or args.speed <= 0:
        parser.error("--speed must be finite and positive")
    if args.replay and not args.viewer:
        parser.error("--replay requires --viewer")
    if args.ffmpeg and not args.ffmpeg.is_file():
        parser.error("--ffmpeg does not point to an existing file")

    cell = Workcell(read_timeline())
    scene = SkillsScene(cell)
    if args.replay:
        trace = json.loads(args.replay.read_text(encoding="utf-8"))
    else:
        trace, summary = run_comparison(cell, scene, args.out, render=not args.no_render,
                                        ffmpeg=args.ffmpeg or shutil.which("ffmpeg"))
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    if args.viewer:
        play(scene, load_rows(trace), args.speed, args.camera)


if __name__ == "__main__":
    main()
