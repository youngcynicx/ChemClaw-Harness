"""Interrupt and resume actual recorded MuJoCo skills at four mechanical boundaries."""

import argparse
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from chemclaw_v03.motion import MotionBackend, MotionInterrupted, MotionPlan, frames_equal
from chemclaw_v03.recording import read_trajectory
from chemclaw_v03.runtime import file_hash, write_json
from chemclaw_v03.store import EventStore


PROBES = (
    ("held_module", "W32-layout-r0-1", "module_transfer"),
    ("held_vial", "W32-01-open_vial", "vial_transit"),
    ("detached_cap", "S01-01-open_vial", "cap_extraction_clear"),
    ("after_aspiration", "S01-10-aspirate", "aspirate"),
)


class InjectedInterruption(RuntimeError):
    pass


def probe(folder, event, label, phase):
    raw_path = folder / event["trajectory"]
    if file_hash(raw_path) != event["trajectory_sha256"]:
        raise ValueError(f"Applied trace digest mismatch: {event['step_id']}")
    tape = read_trajectory(raw_path)
    frames = tuple(tape["frames"])
    candidates = [i for i, frame in enumerate(frames) if frame["phase"] == phase]
    if not candidates:
        raise ValueError(f"Missing physical phase: {phase}")
    stop_index = candidates[len(candidates) // 2]
    backend = MotionBackend(tape["layout_id"])
    approved = backend.validate(MotionPlan({"id": event["step_id"]}, frames, {}, {}, ()))
    visited = []

    def stop(_data, frame):
        visited.append(frame)
        if len(visited) == stop_index + 1:
            raise InjectedInterruption(label)

    interrupted = None
    try:
        backend.execute(approved, stop)
    except MotionInterrupted as exc:
        interrupted = exc.details
    if interrupted is None:
        raise AssertionError(f"Probe did not interrupt: {label}")

    def resumed_frame(_data, frame):
        visited.append(frame)

    result = backend.execute(approved, resumed_frame, resume=interrupted)
    assert result["audit"]["status"] == "passed"
    assert len(visited) == len(frames) and all(frames_equal(a, b) for a, b in zip(visited, frames))
    original_marks = [frame["mark"] for frame in frames if "mark" in frame]
    assert [frame["mark"] for frame in visited if "mark" in frame] == original_marks
    assert frames_equal(result["checkpoint"], frames[-1])
    checkpoint = {key: interrupted[key] for key in ("index", "phase", "checkpoint", "applied_mark")}
    return {"case": label, "passed": True, "sequence": event["seq"], "step_id": event["step_id"],
            "source_trajectory_sha256": event["trajectory_sha256"], "interrupted": checkpoint,
            "samples_visited_once": len(visited), "observed_marks_in_order": original_marks, "final_audit": result["audit"]}


def check(state_dir, run_id, out):
    store = EventStore(state_dir)
    folder = store.directory / "runs" / run_id
    events = {event["step_id"]: event for event in store.events(run_id)["events"] if event.get("trajectory")}
    result = {"run_id": run_id, "scope": "reapplication_of_committed_simulated_motion", "cases": []}
    for label, step_id, phase in PROBES:
        record = probe(folder, events[step_id], label, phase)
        result["cases"].append(record)
        write_json(out, result)
        print(f"{label}: {record['samples_visited_once']} applied states and all motion marks visited once", flush=True)
    result["passed"] = True
    write_json(out, result)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("run_id")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    check(args.state_dir, args.run_id, args.out)
