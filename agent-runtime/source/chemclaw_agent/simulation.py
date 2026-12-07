"""Adapt the existing compiler, MuJoCo runtime and presentation builder."""

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import csv
from contextlib import closing
from hashlib import sha256
from html import escape
from io import StringIO
import os
from pathlib import Path
import shutil
import sqlite3
from tempfile import TemporaryDirectory
import zipfile

from chemclaw_v032.campaign_groups import compile_group, group_presentation, run_group
from chemclaw_v032.protocol import Rejected, load_json, registered_protocols
from chemclaw_v032.report import export_report
from chemclaw_v032.runtime import Runtime, atomic_write, compile_campaign, file_hash, write_json
from chemclaw_v032.store import dumps, replay

from .capabilities import REFERENCE_GROUP, SHARED_LAYOUT, selector


def simulation_definition(request):
    stages = [selector(**stage) for stage in request["stages"]]
    if len(stages) == 1:
        return {"single": stages[0]}
    for stage in stages:
        stage.pop("layout_id", None)
    if len(stages) == len(REFERENCE_GROUP["runs"]):
        for stage, reference in zip(stages, REFERENCE_GROUP["runs"], strict=True):
            if prefix := reference.get("sample_prefix"):
                stage["sample_prefix"] = prefix
    return {"group": {"schema": "chemclaw.campaign.group.v1", "layout_id": SHARED_LAYOUT, "runs": stages}}


def compile_protocol(request):
    definition = simulation_definition(request)
    if "single" in definition:
        plan, layout, world = compile_campaign(definition["single"])
        return definition, [plan], layout, world, None
    observation, plans, layout, world = compile_group(definition["group"])
    return definition, plans, layout, world, observation


def plan_campaign(plans):
    return [{"protocol_id": plan["protocol_id"], "profile": plan["profile"],
             "steps": len(plan["steps"]), "operations": dict(Counter(step["kind"] for step in plan["steps"])),
             "requirements": plan["requirements"],
             "material": registered_protocols()[plan["protocol_id"]]["material"],
             "compiled_sha256": sha256(dumps(plan).encode()).hexdigest()} for plan in plans]


def plan_workspace(layout, world, observation):
    if observation:
        return {key: observation[key] for key in ("layout_id", "workspace_envelope", "registered_modules",
                                                   "tip_rack_envelopes", "available_unoccupied_docks",
                                                   "initial_geometry_audit", "blockers")}
    from chemclaw_v032.motion import MotionBackend, SkillBuilder

    backend = MotionBackend(layout["layout_id"])
    return {"layout_id": layout["layout_id"], "workspace_envelope": backend.workspace.compile(world),
            "tip_rack_envelopes": backend.workspace.racks(), "registered_modules": world["modules"],
            "initial_geometry_audit": backend.auditor.evaluate((SkillBuilder(backend, world, world).frames[0],)),
            "blockers": []}


def validate_plan(workspace):
    if workspace["blockers"]:
        raise Rejected("group_resource_preflight_blocked", blockers=workspace["blockers"])
    if not all(rack["passed"] for rack in workspace["tip_rack_envelopes"].values()):
        raise Rejected("tip_rack_envelope_incompatible")
    if workspace["initial_geometry_audit"]["status"] != "passed":
        raise Rejected("independent_assembly_audit_rejected")
    return {"status": "passed", "evidence": "initial_assembly_and_resources",
            "skill_trajectory_gate": "independent_audit_before_and_after_each_applied_skill"}


def execute_simulation(runtime, plan, run_id, *, resume=False):
    if "group" in plan:
        if resume:
            continue_member(runtime)
        return run_group(plan["group"], runtime.store.directory)
    created = runtime.store.runs()
    if not created:
        response = runtime.create(plan["single"], run_id, start=False)
        core_id = response["run_id"]
    else:
        core_id = created[0]["run_id"]
        if resume:
            continue_member(runtime)
    state = runtime.store.snapshot(core_id)
    if state["status"] not in {"completed", "failed", "stopped", "paused"} and not runtime.run(core_id):
        raise Rejected("run_control_busy")
    return runtime.store.snapshot(core_id)


def continue_member(runtime):
    for member in runtime.store.runs():
        core_id = member["run_id"]
        state = runtime.store.snapshot(core_id)
        if state["status"] == "paused":
            # Use a fresh command key per checkpoint, including repeated user pauses.
            runtime.store.control(core_id, "resume", f"agent-resume-{state['last_event_seq']}")
        if state["status"] == "failed":
            runtime.store.retry(core_id, f"agent-retry-{state['last_event_seq']}")
        elif state["status"] == "stopped":
            raise Rejected("stopped_simulation_requires_review")


def query_run_status(directory):
    if not (directory / "campaign.sqlite3").is_file():
        return {"members": []}
    runtime = Runtime(directory)
    members = []
    for item in runtime.store.runs():
        state = runtime.store.snapshot(item["run_id"])
        out = {name: state.get(name) for name in ("run_id", "campaign_ordinal", "protocol_id", "status", "phase",
                                                 "progress", "last_error", "last_event_seq", "planning_progress",
                                                 "physical_state", "inventory", "process_devices", "verification",
                                                 "process_jobs", "campaign_time_s", "modules")}
        out["stocks"] = {vial["stock_id"]: vial["liquid"]["volume_uL"] for vial in state["vials"].values()
                         if vial["stock_id"]}
        out["samples"] = [{"id": key, "state": sample["process_state"]} for key, sample in state["samples"].items()]
        members.append(out)
    return {"members": sorted(members, key=lambda member: member["campaign_ordinal"] or 1)}


def verify_results(runtime, group):
    members = runtime.store.runs()
    if not members or len(members) != (len(group["runs"]) if group else 1):
        raise Rejected("missing_completed_members")
    verified = {}
    for member in members:
        member_id = member["run_id"]
        world = runtime.store.snapshot(member_id)
        events = runtime.store.events(member_id)["events"]
        folder = runtime.run_dir(member_id)
        if (world["status"] != "completed" or not world.get("verification", {}).get("passed")
                or runtime.store.pending(member_id) or replay(events) != world):
            raise Rejected("simulation_state_not_verified", member_id=member_id)
        initial = load_json(folder / "initial-readback.json")
        if initial["audit"]["status"] != "passed":
            raise Rejected("initial_geometry_evidence_missing", member_id=member_id)
        count, needed = 0, Counter()
        tip_specs = Counter()
        for event in events:
            if event["kind"] in {"layout.placed.committed", "cap.parked.committed", "cap.closed.committed",
                                 "tip.attached.committed", "tip.ejected.committed", "liquid.aspirate.committed",
                                 "liquid.dispense.committed", "liquid.mix.committed", "vial.placed.committed"}:
                needed[event["kind"]] += not bool(event.get("trajectory"))
            if event["kind"] == "tip.attached.committed":
                if event.get("tip_spec_id") != "long":
                    raise Rejected("unexpected_tip_spec_in_applied_event", member_id=member_id, seq=event["seq"])
                tip_specs[event["tip_spec_id"]] += 1
            if not event.get("trajectory"):
                continue
            tape = (folder / event["trajectory"]).resolve()
            if (not tape.is_relative_to(folder.resolve()) or event.get("audit", {}).get("status") != "passed"
                    or file_hash(tape) != event.get("trajectory_sha256")):
                raise Rejected("applied_trajectory_evidence_invalid", member_id=member_id, seq=event["seq"])
            count += 1
        if not count or sum(needed.values()):
            raise Rejected("trajectory_evidence_incomplete", member_id=member_id)
        verified[member_id] = {"event_count": len(events), "independently_audited_trajectories": count,
                               "applied_tips_by_spec": dict(tip_specs), "verification": world["verification"],
                               "audit_file": f"simulation/runs/{member_id}/audit.json"}
    if group:
        group_presentation(runtime)  # validates both continuous handoffs and the global journal
    return {"status": "passed", "members": verified, "continuous_handoffs": group["handoffs"] if group else []}


def browser_path():
    configured = os.environ.get("CHEMCLAW_BROWSER")
    if configured:
        path = Path(configured)
        if path.is_file():
            return path.resolve()
        raise Rejected("configured_browser_unavailable")
    for name in ("chromium", "chromium-browser", "google-chrome", "chrome", "msedge"):
        if found := shutil.which(name):
            return Path(found)
    for base in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        if root := os.environ.get(base):
            for name in ("Google/Chrome/Application/chrome.exe", "Microsoft/Edge/Application/msedge.exe"):
                path = Path(root) / name
                if path.is_file():
                    return path
    raise Rejected("chromium_browser_unavailable")


def render_recordings(runtime, folder, group, *, size, emit):
    # Import the existing capture implementation as a module from the release tree.
    from tools.build_presentation import browser_capture, timeline
    from chemclaw_v032.recording import ffmpeg_executable, render_run
    from chemclaw_v032.scene import Workcell

    if group:
        group, events, tapes, start = group_presentation(runtime)
        layout, core_id = group["layout_id"], group["campaign_group_id"]
    else:
        core_id = runtime.store.runs()[0]["run_id"]
        layout = runtime.store.snapshot(core_id)["layout_id"]
        events = runtime.store.events(core_id)["events"]
        tapes = runtime.run_dir(core_id)
        start = load_json(tapes / "initial-readback.json")["frame"]
    out = folder / "recordings"
    out.mkdir(exist_ok=True)
    browser, ffmpeg = browser_path(), ffmpeg_executable()
    width, height = size

    def capture_camera():
        index_path = out / "video_index.json"
        if index_path.is_file():
            index = load_json(index_path)
            if (index["run_id"] == core_id and index["last_event_seq"] == len(events) and index["render_mode"] == "CLEAN"
                    and all((out / name).is_file() for name in index["cameras"].values())):
                return index
            raise Rejected("stored_recording_index_mismatch")
        for camera in ("overview", "overhead"):
            (out / f"{camera}_clean.mp4").unlink(missing_ok=True)
            (out / f"{camera}_clean.encoding.mp4").unlink(missing_ok=True)
            log = out / f"{camera}.ffmpeg.log"
            if log.is_file():
                log.replace(out / f"{camera}.previous.ffmpeg.log")
        return render_run(Workcell(layout), tapes, events, out, run_id=core_id, mode="CLEAN",
                          ffmpeg=ffmpeg, initial_frame=start, width=width, height=height)

    def capture_web():
        if not (out / "web_capture_index.json").is_file():
            (out / "web_feedback.mp4").unlink(missing_ok=True)
            (out / "web_feedback.encoding.mp4").unlink(missing_ok=True)
        return browser_capture(runtime, core_id, folder, out, browser, width, height, ffmpeg)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = {"mujoco": pool.submit(capture_camera), "web": pool.submit(capture_web)}
        indices = {}
        for name, pending in futures.items():
            indices[name] = pending.result()
            emit("recording", stream=name, status="rendered")
    timeline(events, indices["mujoco"], indices["web"], out)
    atomic_write(folder / "timeline_sync.json", (out / "timeline_sync.json").read_bytes())
    return {"core_run_id": core_id, "files": sorted([*indices["mujoco"]["cameras"].values(), "web_feedback.mp4"]),
            "timeline": "timeline_sync.json", "frame_count": indices["mujoco"]["frame_count"], "fps": indices["mujoco"]["fps"]}


def generate_experiment_report(runtime, folder, verification, *, status):
    reports = {}
    for member in runtime.store.runs():
        member_id = member["run_id"]
        reports[member_id] = export_report(runtime.store, runtime.run_dir(member_id), member_id)
    if len(reports) == 1:
        member_id = next(iter(reports))
        files = runtime.run_dir(member_id)
        for name in ("events.jsonl", "samples.csv", "inventory.csv"):
            atomic_write(folder / name, (files / name).read_bytes())
    elif reports:
        journal = runtime.store.directory / "group-events.jsonl"
        if journal.is_file():
            atomic_write(folder / "events.jsonl", journal.read_bytes())
        final_id = max(reports, key=lambda key: runtime.store.snapshot(key).get("campaign_ordinal", 0))
        atomic_write(folder / "samples.csv", (runtime.run_dir(final_id) / "samples.csv").read_bytes())
        inventory = StringIO(newline="")
        writer = csv.writer(inventory)
        writer.writerow(["member_run_id", "account", "volume_uL", "amounts_nmol", "source_uL"])
        for member_id in reports:
            with (runtime.run_dir(member_id) / "inventory.csv").open(encoding="utf-8-sig", newline="") as src:
                reader = csv.reader(src)
                next(reader)
                writer.writerows([member_id, *row] for row in reader)
        atomic_write(folder / "inventory.csv", inventory.getvalue().encode("utf-8-sig"))
    write_json(folder / "audit.json", verification)
    links = "".join(f'<li><a href="simulation/runs/{member}/report.html">{member}</a> · '
                    f'{escape(report["status"])} · {report["progress"]["samples_archived"]} archived</li>'
                    for member, report in reports.items())
    recordings = ""
    if status == "completed":
        recordings = '<p><a href="recordings/overview_clean.mp4">Overview</a> · ' \
                     '<a href="recordings/overhead_clean.mp4">Overhead</a> · ' \
                     '<a href="recordings/web_feedback.mp4">Web feedback</a> · ' \
                     '<a href="timeline_sync.json">Timeline</a></p>'
    doc = f"""<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>ChemClaw · {folder.name}</title>
<style>main{{font:16px system-ui;max-width:55rem;margin:3rem auto;padding:0 1rem;color:#142937}}li{{margin:.6rem 0}}</style>
<main><h1>{folder.name}</h1><p>{escape(status)} · Offline MuJoCo simulation</p>
<p>Volumes and sample states are simulated. Material identity, yield and particle sizes are unmeasured.</p>
<ul>{links}</ul><p><a href="events.jsonl">Events</a> · <a href="samples.csv">Samples</a> ·
<a href="inventory.csv">Inventory</a> · <a href="audit.json">Independent audit</a></p>{recordings}</main></html>"""
    atomic_write(folder / "report.html", doc.encode())


def export_run_artifacts(folder, *, final_status=None, final_trace=None):
    name = folder.name + ".zip"
    target = folder / name
    tmp = folder / (name + ".part")
    try:
        with TemporaryDirectory(prefix="chemclaw-export-") as snapshot, zipfile.ZipFile(
                tmp, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=3) as archive:
            source_db = folder / "simulation" / "campaign.sqlite3"
            if source_db.is_file():
                copy = Path(snapshot) / "campaign.sqlite3"
                with closing(sqlite3.connect(source_db)) as source, closing(sqlite3.connect(copy)) as target_db:
                    source.backup(target_db)
                archive.write(copy, f"{folder.name}/simulation/{copy.name}")
            for path in sorted(folder.rglob("*")):
                if not path.is_file() or path.is_symlink() or not path.resolve().is_relative_to(folder.resolve()):
                    continue
                relative = path.relative_to(folder)
                if ({"audit-cache", "control"} & set(relative.parts) or path.name.startswith(".")
                        or path.suffix in {".zip", ".part", ".log"} or "campaign.sqlite3" in path.name
                        or path.name.endswith(".encoding.mp4")):
                    continue
                entry = Path(folder.name) / relative
                if relative.as_posix() == "status.json" and final_status:
                    archive.writestr(entry.as_posix(), dumps(final_status) + "\n")
                elif relative.as_posix() == "agent_trace.jsonl" and final_trace:
                    archive.writestr(entry.as_posix(), path.read_bytes() + (dumps(final_trace) + "\n").encode())
                else:
                    archive.write(path, entry)
        tmp.replace(target)
    finally:
        tmp.unlink(missing_ok=True)
    return target
