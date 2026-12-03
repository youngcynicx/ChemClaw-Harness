"""Run the prescribed campaign matrix and persist each result before advancing."""

import argparse
from pathlib import Path
import sys
from time import monotonic, sleep

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from chemclaw_v03.protocol import load_json
from chemclaw_v03.runtime import Runtime, write_json
from chemclaw_v03.store import FINISHED, dumps, replay


def attempt(runtime, case, layout_id):
    request = {"protocol_id": "zif8_screen_v1", "profile": "full", "layout_id": layout_id}
    reference = runtime.create(request, f"gate-matrix-{case}", start=False)
    run_id = reference["run_id"]
    current = runtime.store.snapshot(run_id)
    if current["status"] not in FINISHED:
        if current["status"] == "paused":
            runtime.store.control(run_id, "resume", f"gate-matrix-resume-{case}-{current['last_event_seq']}")
        print(dumps({"case": case, "run_id": run_id, "layout_id": layout_id, "status": current["status"]}), flush=True)
        if not runtime.run(run_id):
            raise RuntimeError(f"Campaign store already in use: {runtime.store.directory}")
    saved = runtime.store.snapshot(run_id)
    events = runtime.store.events(run_id)["events"]
    applied = [event for event in events if event.get("trajectory")]
    verification = saved.get("verification", {})
    counter = saved["progress"]
    passed = (saved["status"] == "completed" and verification.get("passed") and replay(events) == saved
              and counter["completed_steps"] == counter["total_steps"] and counter["work_completed"] == 3
              and counter["samples_archived"] == 18 and counter["relocations"] > 0
              and bool(applied) and all(event["audit"]["status"] == "passed" for event in applied))
    return {"case": case, "run_id": run_id, "layout_id": layout_id, "status": saved["status"], "passed": bool(passed),
            "progress": counter, "last_event_seq": saved["last_event_seq"], "verified_applied_paths": len(applied),
            "reused_exact_independent_audits": sum(event["audit"].get("independent_cache_hit", False) for event in applied),
            "reason": (saved.get("last_error") or {}).get("reason"), "artifacts": f"runs/{run_id}"}


def mini_recording(path, run_id, last_event_seq, wait_seconds):
    deadline = monotonic() + wait_seconds
    while True:
        for media in (path / "video-complete", path / "video"):
            index = media / "video_index.json"
            if not index.is_file():
                continue
            recording = load_json(index)
            if (recording.get("run_id") == run_id and recording.get("events")
                    and recording["events"][-1]["event_seq"] == last_event_seq
                    and all((media / f"{camera}.mp4").is_file() for camera in ("overview", "overhead"))):
                return media
        if monotonic() >= deadline:
            raise ValueError("Gate 2 needs both recorded views through the final committed event")
        sleep(1)


def encode_default(runtime, case, ffmpeg):
    from chemclaw_v03.recording import render_run
    from chemclaw_v03.scene import Workcell

    run_id = case["run_id"]
    folder = runtime.run_dir(run_id)
    video = folder / "video"
    if not (video / "video_index.json").is_file():
        initial = load_json(folder / "initial-readback.json")["frame"]
        events = runtime.store.events(run_id)["events"]
        print(dumps({"case": "default-video", "run_id": run_id, "status": "encoding"}), flush=True)
        render_run(Workcell(case["layout_id"]), folder, events, video, run_id=run_id, ffmpeg=ffmpeg,
                   initial_frame=initial, width=1152, height=720, fps=20, speed=12)
    return str(video / "video_index.json")


def verify_matrix(out, mini_dir, mini_run, scope, wait_seconds, ffmpeg):
    section = Runtime(mini_dir)
    mini = section.store.snapshot(mini_run)
    if (mini["profile"] != "mini" or mini["status"] != "completed" or not mini.get("verification", {}).get("passed")
            or mini["progress"]["samples_archived"] != 4 or mini["progress"]["relocations"] < 1):
        raise ValueError("Gate 2 requires an applied, audited mini campaign before starting the full matrix")
    mini_recording(section.run_dir(mini_run), mini_run, mini["last_event_seq"], wait_seconds)
    runtime = Runtime(out)
    matrix = [("default", "grid")]
    if scope == "reliability":
        matrix.extend((f"default-repeat-{i}", "grid") for i in range(1, 4))
        matrix.extend((layout, layout) for layout in ("services", "split"))
    receipt = {"scope": scope, "gate2_run_id": mini_run, "cases": [], "all_requested_passed": False}
    for name, layout_id in matrix:
        result = attempt(runtime, name, layout_id)
        receipt["cases"].append(result)
        write_json(out / "validation-status.json", receipt)
        print(dumps(result), flush=True)
        if name == "default" and not result["passed"]:
            break
        if name == "default" and ffmpeg:
            result["video_index"] = encode_default(runtime, result, ffmpeg)
            write_json(out / "validation-status.json", receipt)
    receipt["all_requested_passed"] = len(receipt["cases"]) == len(matrix) and all(item["passed"] for item in receipt["cases"])
    write_json(out / "validation-status.json", receipt)
    return 0 if receipt["all_requested_passed"] else 2


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--mini-state", type=Path, required=True)
    parser.add_argument("--mini-run", required=True)
    parser.add_argument("--scope", choices=("default", "reliability"), default="default")
    parser.add_argument("--wait-for-mini-media", type=int, default=0)
    parser.add_argument("--ffmpeg", type=Path)
    args = parser.parse_args()
    raise SystemExit(verify_matrix(args.out, args.mini_state, args.mini_run, args.scope, args.wait_for_mini_media, args.ffmpeg))
