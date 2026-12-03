"""Run the PRD's fault probes in disposable simulation campaigns and retain their evidence."""

import argparse
from copy import deepcopy
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from threading import Thread
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from chemclaw_v03.motion import MotionBackend, MotionRejected
from chemclaw_v03.planning import Prepared, plan_group
from chemclaw_v03.protocol import Rejected, load_json
from chemclaw_v03.runtime import Runtime, compile_campaign, file_hash, write_json
from chemclaw_v03.server import WorkbenchServer
from chemclaw_v03.store import replay
from chemclaw_v03.world import liquid, pass_time, project_step, station


REQUEST = {"layout_id": "grid", "profile": "mini"}
MOVE = {"id": "fault-fixture-move", "kind": "relocate_module", "phase": "working_liquids", "module_id": "M03", "dock_id": "D2"}


def require(condition, reason):
    if not condition:
        raise AssertionError(reason)


def isolated(path):
    runtime = Runtime(path)
    run = runtime.create(REQUEST, "fault-fixture", start=False)["run_id"]
    return runtime, run


def replayed(runtime, run):
    events = runtime.store.events(run)["events"]
    state = runtime.store.snapshot(run)
    require(replay(events) == state, "Durable event replay differs from the snapshot")
    return state, events


def projected_guard(plan, layout, state, step):
    snapshot = deepcopy(state)
    try:
        project_step(state, step, plan, layout)
    except Rejected as error:
        require(state == snapshot, "Rejected preflight mutated the input world")
        return {"reason": error.reason, "details": error.details, "world_unchanged": True, "step_id": step["id"]}
    return {"reason": "unexpected_acceptance", "step_id": step["id"]}


def world_cases():
    plan, layout, initial = compile_campaign(REQUEST)
    first, second, attach, aspirate, dispense = plan["steps"][:5]
    missing_tip = deepcopy(initial)
    missing_tip["tips"].pop(attach["tip_id"])
    occupied_clamp = deepcopy(initial)
    occupied_clamp["vials"][second["vial_id"]]["location"] = station("clamp", 1)
    wrong_cap = deepcopy(initial)
    wrong_cap["caps"][initial["vials"][first["vial_id"]]["cap_id"]]["vial_id"] = second["vial_id"]
    full_waste = deepcopy(initial)
    full_waste["inventory"]["tips_used"] = plan["devices"]["adp1000_sim"]["tip_waste_capacity"]
    yield "fixed_clamp_occupied", "clamp_or_vial_location_unavailable", plan, layout, occupied_clamp, first
    yield "wrong_cap_identity", "wrong_cap_identity", plan, layout, wrong_cap, first
    yield "clean_tip_missing", "clean_tip_unavailable", plan, layout, missing_tip, {**attach, "depends_on": []}
    yield "tip_waste_full", "tip_waste_full", plan, layout, full_waste, {**attach, "depends_on": []}
    yield "dock_occupied", "occupied_destination_dock", plan, layout, initial, {**MOVE, "dock_id": "D1"}

    opened = project_step(initial, first, plan, layout)
    one_slot = deepcopy(layout)
    one_slot["stations"]["cap_parking"]["slots"] = 1
    yield "cap_parking_full", "cap_parking_full", plan, one_slot, opened, second

    transfer = project_step(project_step(opened, second, plan, layout), attach, plan, layout)
    empty_stock = deepcopy(transfer)
    empty_stock["vials"][aspirate["vial_id"]]["liquid"] = liquid()
    yield "stock_below_dead_volume", "insufficient_liquid_above_dead_volume", plan, layout, empty_stock, aspirate
    loaded = project_step(transfer, aspirate, plan, layout)
    yield "zero_dispense", "bad_protocol_field", plan, layout, loaded, {**dispense, "volume_uL": 0}

    aging = initial
    sample_open = next(step for step in plan["steps"] if step["phase"] == "characterization"
                       and step["kind"] == "open_vial" and step["vial_id"] == "V-S01")
    for step in plan["steps"]:
        if step["phase"] == "characterization":
            break
        aging = project_step(aging, step, plan, layout, duration_s=1)
    pass_time(aging, aging["samples"]["S01"]["ready_at_s"] - 1.)
    first_open = next(step for step in plan["steps"] if step["id"] == sample_open["depends_on"][0])
    aging = project_step(aging, first_open, plan, layout)
    yield "sampling_before_aging", "aging_time_not_met", plan, layout, aging, sample_open


def planning_probe(case):
    plan, layout, before = compile_campaign(REQUEST)
    if case == "no_operational_dock":
        layout["unavailable_docks"] = [name for name, dock in layout["docks"].items() if dock["role"] == "operation"]
    elif case == "planning_budget":
        plan["devices"]["planning"]["max_preflights_per_group"] = 0
    else:
        before["vials"][plan["steps"][0]["vial_id"]]["position_evidence"] = "unknown"
    snapshot = deepcopy(before)
    try:
        plan_group(before, plan["groups"][0], plan, layout, None, MotionRejected, audits=None)
    except Rejected as error:
        require(before == snapshot, "Planner mutated a rejected input world")
        return {"reason": error.reason, "details": error.details, "world_unchanged": True}
    return {"reason": "unexpected_acceptance"}


def durable_probe(path):
    runtime, run = isolated(path)
    plan, layout = runtime.store.definition(run)
    backend = MotionBackend("grid")
    runtime._initialise(run, plan, layout, backend)
    runtime._status(run, "running", "layout.selected", method="isolated_fault_probe")
    before = runtime.store.snapshot(run)
    motion = backend.preflight(MOVE, before, project_step(before, MOVE, plan, layout))
    with runtime.store.write() as database:
        database.execute("""CREATE TRIGGER fault_commit BEFORE INSERT ON events
            WHEN json_extract(NEW.event, '$.kind') = 'layout.placed.committed'
            BEGIN SELECT RAISE(ABORT, 'injected event persistence failure'); END""")
    try:
        runtime._apply(run, Prepared(MOVE, before["world_revision"], motion), plan, layout, backend)
    except sqlite3.IntegrityError as error:
        require(str(error) == "injected event persistence failure", "Unexpected SQLite rejection")
    else:
        raise AssertionError("Expected transaction aborted by the persistence fault")
    uncommitted, _ = replayed(runtime, run)
    receipt_id = runtime.store.pending(run)["transaction_id"]
    folder = runtime.run_dir(run)
    receipt = load_json(folder / "receipts" / f"{receipt_id}.json")
    require(uncommitted["done"] == before["done"] and uncommitted["inventory"] == before["inventory"], "Partial commit survived rollback")
    require(file_hash(folder / receipt["trajectory"]) == receipt["trajectory_sha256"], "Missing applied tape after failure")
    with runtime.store.write() as database:
        database.execute("DROP TRIGGER fault_commit")
    restored = Runtime(path)
    require(restored._recover_intent(run, plan, layout), "Recovery rejected readback")
    require(restored._recover_intent(run, plan, layout), "Recovery should be idempotent")
    final, events = replayed(restored, run)
    matched = [event for event in events if event["kind"] == "layout.placed.committed"]
    require(final["done"] == [MOVE["id"]] and len(matched) == 1, "Recovered motion committed more than once")
    require(final["modules"]["M03"]["location"]["dock_id"] == "D2", "Recovered module at wrong dock")
    return {"reason": "rolled_back_then_committed_verified_receipt_once", "run_id": run, "committed_seq": matched[0]["seq"],
            "trajectory_sha256": receipt["trajectory_sha256"], "artifacts": f"{path.name}/runs/{run}"}


def abrupt_child(path):
    runtime, run = isolated(path)
    plan, _ = runtime.store.definition(run)
    runtime._status(run, "running", "campaign.started")
    runtime.store.begin_step(run, plan["steps"][0], 0)
    os._exit(71)


def abrupt_probe(path):
    child = subprocess.run([sys.executable, "-B", __file__, "--abrupt-child", str(path)], timeout=25, check=False)
    require(child.returncode == 71, f"Child exit code {child.returncode}")
    restored = Runtime(path)
    run = restored.store.runs()[0]["run_id"]
    before = restored.store.snapshot(run)
    require(restored.store.pending(run) is not None, "Pending intent missing after abrupt process death")
    restored.run(run)
    state, events = replayed(restored, run)
    require(state["status"] == "stopped" and state["physical_state"] == "unknown", "Unverified action should stop")
    require(state["vials"] == before["vials"] and state["inventory"] == before["inventory"] and not state["done"], "Unverified action changed the ledger")
    return {"reason": state["last_error"]["reason"], "run_id": run, "exit_code": child.returncode, "last_seq": events[-1]["seq"],
            "artifacts": f"{path.name}/runs/{run}", "state": state["physical_state"]}


def stale_scene_probe(path):
    runtime = Runtime(path)
    plan, layout, initial = compile_campaign(REQUEST)
    layout["docks"]["D2"]["xy_mm"][0] += 1
    run = "ZIF8-FA0C20261203"
    initial.update(run_id=run, physical_state="uninitialised", started_wall_utc=None, ended_wall_utc=None)
    runtime.store.create("fault-changed-layout", REQUEST, plan, layout, initial)
    runtime.run(run)
    state, events = replayed(runtime, run)
    require(state["status"] == "failed" and not state["done"] and not any(event.get("trajectory") for event in events),
            "Changed scene allowed motion")
    return {"reason": state["last_error"]["reason"], "run_id": run, "last_seq": events[-1]["seq"],
            "artifacts": f"{path.name}/runs/{run}", "applied_paths": 0}


def reconnected_probe(path):
    runtime, run = isolated(path)
    with WorkbenchServer(("127.0.0.1", 0), runtime) as server:
        serving = Thread(target=server.serve_forever, daemon=True)
        serving.start()
        endpoint = f"http://127.0.0.1:{server.server_port}/api/v2/runs/{run}/stream"
        try:
            with urlopen(endpoint, timeout=5) as first:
                received = next(json.loads(line[5:]) for line in first if line.startswith(b"data:"))
            runtime.store.control(run, "stop", "stop-during-disconnect")
            runtime._control_boundary(run)
            with urlopen(Request(endpoint, headers={"Last-Event-ID": str(received["seq"])}), timeout=5) as resumed:
                events = [json.loads(line[5:]) for line in resumed if line.startswith(b"data:")]
            state, durable = replayed(runtime, run)
            require(state["status"] == "stopped" and [received, *events] == durable, "Reconnection skipped or replayed an event")
            return {"reason": "cursor_resumed_exact_durable_events", "run_id": run, "disconnect_after_seq": received["seq"],
                    "reconnected_seq": [event["seq"] for event in events], "artifacts": f"{path.name}/campaign.sqlite3"}
        finally:
            server.shutdown()
            serving.join(timeout=5)


def check(path):
    path.mkdir(parents=True, exist_ok=False)
    report = {"schema": "chemclaw.reliability.faults.v1", "cases": [], "passed": False}

    def record(name, expected, probe):
        try:
            observed = probe()
        except Exception as error:
            observed = {"reason": "probe_error", "error_type": type(error).__name__, "error": str(error)}
        result = {"case": name, "expected": expected, "observed": observed, "passed": observed["reason"] == expected}
        report["cases"].append(result)
        write_json(path / "checks.json", report)
        print(json.dumps(result), flush=True)

    for name, expected, *args in world_cases():
        record(name, expected, lambda: projected_guard(*args))
    for name, expected in (("no_operational_dock", "insufficient_operational_docks_or_buffer"),
                           ("planning_budget", "budget_exhausted"), ("unknown_vial_position", "unable_to_resolve_required_vial")):
        record(name, expected, lambda: planning_probe(name))
    record("process_interruption", "application_readback_uncertain_after_process_interruption", lambda: abrupt_probe(path / "process-interruption"))
    record("layout_revision_changed", "layout_definition_differs_from_run_snapshot", lambda: stale_scene_probe(path / "changed-layout"))
    record("logging_transaction_failed", "rolled_back_then_committed_verified_receipt_once", lambda: durable_probe(path / "persistence"))
    record("workbench_disconnect_reconnect", "cursor_resumed_exact_durable_events", lambda: reconnected_probe(path / "workbench"))
    report["passed"] = all(case["passed"] for case in report["cases"])
    write_json(path / "checks.json", report)
    return 0 if report["passed"] else 2


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    scope = parser.add_mutually_exclusive_group(required=True)
    scope.add_argument("--out", type=Path)
    scope.add_argument("--abrupt-child", type=Path)
    args = parser.parse_args()
    if args.abrupt_child:
        abrupt_child(args.abrupt_child)
    raise SystemExit(check(args.out))
