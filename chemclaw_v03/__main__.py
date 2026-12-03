"""Run the deterministic campaign or serve the localhost research workbench."""

import argparse
import logging
from pathlib import Path
from uuid import uuid4

from .planning import ready_group
from .protocol import Rejected, load_json
from .runtime import Runtime, compile_campaign, write_json
from .store import dumps
from .world import layouts, pass_time, project_step, verify_world


def request(args):
    return {"profile": args.profile, "layout_id": args.layout, "protocol_id": "zif8_screen_v1",
            **({"protocol": load_json(args.protocol)} if args.protocol else {})}


def options(parser):
    parser.add_argument("--profile", choices=("mini", "full"), default="full")
    parser.add_argument("--layout", choices=layouts(), default="grid")
    parser.add_argument("--protocol", type=Path)


def project(args):
    plan, layout, world = compile_campaign(request(args))
    while True:
        group, wake = ready_group(plan, world)
        if wake is not None:
            pass_time(world, wake)
            continue
        if group is None:
            break
        step_ids = set(group["step_ids"])
        for step in plan["steps"]:
            if step["id"] in step_ids:
                world = project_step(world, step, plan, layout, duration_s=1)
    verification = verify_world(world, plan)
    result = {"kind": "software_ledger_projection", "evidence": "planned", "physical_execution": False,
              "progress": world["progress"], "requirements": plan["requirements"], "verification": verification,
              "final_stock_uL": {vial["stock_id"]: vial["liquid"]["volume_uL"] for vial in world["vials"].values()
                                 if vial["stock_id"]},
              "final_sample_uL": {vial["sample_id"]: vial["liquid"]["volume_uL"] for vial in world["vials"].values()
                                  if vial["sample_id"]}}
    if args.out:
        write_json(args.out, result)
    print(dumps(result), flush=True)
    return 0 if verification["passed"] else 2


def run(args):
    runtime = Runtime(args.state_dir)
    key = args.idempotency_key or uuid4().hex
    if args.command == "retry":
        response = runtime.store.retry(args.run_id, key)
    elif args.command == "resume":
        response = runtime.store.control(args.run_id, "resume", key)
    else:
        response = runtime.create(request(args), key, start=False)
    run_id = response["run_id"]
    print(dumps({**response, "artifacts": str(runtime.run_dir(run_id))}), flush=True)
    if not runtime.run(run_id):
        return 2
    final = runtime.store.snapshot(run_id)
    progress = final["progress"]
    last_error = final.get("last_error") or {}
    print(dumps({"run_id": run_id, "status": final["status"], "progress": progress,
                 "error": last_error.get("reason"), "report": str(runtime.run_dir(run_id) / "report.json")}), flush=True)
    if args.record and progress["completed_steps"] + progress["relocations"]:
        record_run(runtime, run_id, args)
    return 0 if final["status"] == "completed" else 2


def record_run(runtime, run_id, args):
    from .recording import render_run
    from .scene import Workcell

    world = runtime.store.snapshot(run_id)
    folder = runtime.run_dir(run_id)
    initial = load_json(folder / "initial-readback.json")["frame"]
    events = runtime.store.events(run_id)["events"]
    scene = Workcell(world["layout_id"])
    default = folder / "video"
    if default.exists() and world["status"] == "completed":
        default = folder / "video-complete"
    result = render_run(scene, folder, events, args.video_out or default, run_id=run_id, ffmpeg=args.ffmpeg,
                        initial_frame=initial, width=args.width, height=args.height, fps=args.fps, speed=args.speed)
    print(dumps({**{key: value for key, value in result.items() if key != "events"},
                 "video_directory": str(args.video_out or default), "last_event_seq": events[-1]["seq"]}), flush=True)


def recording_options(parser):
    parser.add_argument("--ffmpeg", type=Path)
    parser.add_argument("--video-out", type=Path)
    parser.add_argument("--width", type=int, default=1280)
    parser.add_argument("--height", type=int, default=800)
    parser.add_argument("--fps", type=int, default=24)
    parser.add_argument("--speed", type=float, default=3.0)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    compile_parser = commands.add_parser("compile", help="Calculate the protocol and check initial resources")
    options(compile_parser)
    project_parser = commands.add_parser("project", help="Exercise the exact ledger without moving simulated hardware")
    options(project_parser)
    project_parser.add_argument("--out", type=Path)
    run_parser = commands.add_parser("run", help="Start an audited headless MuJoCo campaign")
    options(run_parser)
    run_parser.add_argument("--state-dir", type=Path, default=Path("evidence/campaign"))
    run_parser.add_argument("--idempotency-key")
    run_parser.add_argument("--record", action="store_true")
    recording_options(run_parser)
    retry_parser = commands.add_parser("retry", help="Retry a failed plan at a verified checkpoint with prior events intact")
    retry_parser.add_argument("run_id")
    retry_parser.add_argument("--state-dir", type=Path, default=Path("evidence/campaign"))
    retry_parser.add_argument("--idempotency-key")
    retry_parser.add_argument("--record", action="store_true")
    recording_options(retry_parser)
    resume_parser = commands.add_parser("resume", help="Continue a paused campaign from its last verified point")
    resume_parser.add_argument("run_id")
    resume_parser.add_argument("--state-dir", type=Path, default=Path("evidence/campaign"))
    resume_parser.add_argument("--idempotency-key")
    resume_parser.add_argument("--record", action="store_true")
    recording_options(resume_parser)
    record_parser = commands.add_parser("record", help="Re-render the persisted applied frames of one run")
    record_parser.add_argument("run_id")
    record_parser.add_argument("--state-dir", type=Path, default=Path("evidence/campaign"))
    recording_options(record_parser)
    web_parser = commands.add_parser("serve", help="Serve the simulation-only web workbench")
    web_parser.add_argument("--state-dir", type=Path, default=Path("evidence/campaign"))
    web_parser.add_argument("--port", type=int, default=8763)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        if args.command == "compile":
            print(dumps(compile_campaign(request(args))[0]))
        elif args.command == "project":
            return project(args)
        elif args.command in {"run", "retry", "resume"}:
            return run(args)
        elif args.command == "record":
            record_run(Runtime(args.state_dir), args.run_id, args)
        else:
            from .server import serve
            serve(args.state_dir, args.port)
    except (Rejected, OSError, ValueError) as exc:
        print(dumps({"error": getattr(exc, "reason", str(exc)), "details": getattr(exc, "details", {})}), flush=True)
        return 2
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
