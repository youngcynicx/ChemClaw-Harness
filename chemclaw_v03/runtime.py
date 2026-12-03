"""Single-writer campaign runtime with audited preflight, durable intents and readback."""

import gzip
from hashlib import sha256
import logging
import os
from pathlib import Path
import sqlite3
from threading import Lock, Thread
from uuid import uuid4

from .planning import plan_group, ready_group
from .protocol import Rejected, compile_protocol, load_json
from .store import FINISHED, EventStore, dumps, iso_now
from .world import initial_world, load_layout, pass_time, physical_registry, project_step, verify_world, vial_location


LOG = logging.getLogger(__name__)
EVENT_BY_SKILL = {"relocate_module": "layout.placed.committed", "open_vial": "cap.parked.committed",
                  "close_vial": "cap.closed.committed", "attach_tip": "tip.attached.committed",
                  "eject_tip": "tip.ejected.committed", "aspirate": "liquid.aspirate.committed",
                  "dispense": "liquid.dispense.committed", "mix": "liquid.mix.committed",
                  "archive": "sample.archived.committed"}


def atomic_write(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.part")
    try:
        with temporary.open("xb") as output:
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def write_json(path, value):
    atomic_write(path, (dumps(value) + "\n").encode("utf-8"))


def compile_campaign(request):
    if not isinstance(request, dict) or set(request) - {"protocol_id", "profile", "layout_id", "protocol"}:
        raise Rejected("unsupported_campaign_request_fields")
    profile, layout_id = request.get("profile", "full"), request.get("layout_id", "grid")
    if not isinstance(profile, str) or not isinstance(layout_id, str):
        raise Rejected("invalid_campaign_selector")
    if request.get("protocol_id", "zif8_screen_v1") != "zif8_screen_v1":
        raise Rejected("unregistered_protocol")
    layout = load_layout(layout_id)
    plan = compile_protocol(request.get("protocol"), profile=profile)
    initial = initial_world("preflight", plan, layout_id, layout, physical_registry())
    park = layout["stations"]["cap_parking"]
    cap_count = park.get("slots", park.get("rows", 0) * park.get("cols", 0))
    if cap_count < plan["requirements"]["cap_parking"]:
        raise Rejected("initial_cap_parking_capacity_insufficient", available=cap_count)
    tip_count = layout["stations"]["tip_rack"].get("slots", plan["devices"]["adp1000_sim"]["clean_tip_capacity"])
    if tip_count < plan["requirements"]["tips"] + plan["requirements"]["tip_reserve"]:
        raise Rejected("layout_tip_capacity_insufficient", available=tip_count)
    return plan, layout, initial


def first_readback(scene, world):
    data = scene.new_data(world)
    frame = {"qpos": data.qpos.tolist(), "mocap_pos": data.mocap_pos.tolist(), "mocap_quat": data.mocap_quat.tolist(),
             "phase": "initial", "t_s": 0.0, "attachments": {}, "contacts": {},
             "liquid_volume_uL": {name: vial["liquid"]["volume_uL"] for name, vial in world["vials"].items()}}
    return frame


class Runtime:
    def __init__(self, state_dir, *, failure_after=None):
        self.store = EventStore(state_dir)
        self.worker_lock = Lock()
        self.frame_lock = Lock()
        self.worker = None
        self.frames = {}
        self.failure_after = failure_after

    def run_dir(self, run_id):
        if not isinstance(run_id, str) or not run_id.startswith("ZIF8-") or not run_id[5:].isalnum():
            raise Rejected("invalid_run_id")
        return self.store.directory / "runs" / run_id

    def create(self, request, key, *, start=True):
        plan, layout, initial = compile_campaign(request)
        run_id = f"ZIF8-{uuid4().hex[:16].upper()}"
        initial.update(run_id=run_id, started_wall_utc=None, ended_wall_utc=None, physical_state="uninitialised")
        response, added = self.store.create(key, request, plan, layout, initial)
        if added and start:
            self.start(run_id)
        return response

    def restore(self):
        active = next((item for item in self.store.runs() if item["status"] not in FINISHED), None)
        if active:
            self.start(active["run_id"])

    def start(self, run_id):
        with self.worker_lock:
            if self.worker is not None and self.worker.is_alive():
                return
            self.worker = Thread(target=self._run_worker, args=(run_id,), name=f"campaign-{run_id}", daemon=True)
            self.worker.start()

    def _run_worker(self, run_id):
        mine = False
        try:
            mine = self.run(run_id)
        finally:
            with self.worker_lock:
                self.worker = None
            state = self.store.snapshot(run_id)
            if mine and state.get("control_requested") and state["status"] not in FINISHED:
                self.start(run_id)

    def control(self, run_id, action, key):
        response = self.store.control(run_id, action, key)
        self.start(run_id)
        return response

    def publish_frame(self, run_id, event_seq, frame, sim_time_s=0.0):
        with self.frame_lock:
            self.frames[run_id] = (event_seq, iso_now(), frame, sim_time_s)

    def latest_frame(self, run_id):
        with self.frame_lock:
            return self.frames.get(run_id)

    def _status(self, run_id, status, event_kind, **details):
        def update(world):
            if world.get("control_requested"):
                raise Rejected("control_pending")
            world["status"] = status
            if "phase_id" in details:
                world["phase"] = details["phase_id"]
        return self.store.mutate(run_id, event_kind, update, **details)

    def _check_control(self, run_id):
        if self.store.snapshot(run_id).get("control_requested"):
            raise Rejected("control_pending")

    def _control_boundary(self, run_id):
        world = self.store.snapshot(run_id)
        action = world.get("control_requested")
        if not action:
            return world["status"] not in FINISHED | {"paused"}
        accepted = {"pause": "paused", "resume": "running", "stop": "stopped"}[action]

        def acknowledge(snapshot):
            if snapshot.get("control_requested") != action:
                raise Rejected("control_pending")
            snapshot.update(status=accepted, control_requested=None)
            if accepted == "stopped":
                snapshot["ended_wall_utc"] = iso_now()

        try:
            self.store.mutate(run_id, f"control.{action}.confirmed", acknowledge, status=accepted)
        except Rejected as exc:
            if exc.reason != "control_pending":
                raise
            return self._control_boundary(run_id)
        return accepted == "running"

    def _initialise(self, run_id, plan, layout, backend):
        from .motion import SkillBuilder
        from .recording import scene_digest

        world = self.store.snapshot(run_id)
        folder = self.run_dir(run_id)
        write_json(folder / "protocol.json", plan)
        write_json(folder / "layout.json", layout)
        write_json(folder / "initial_world.json", world)
        raw = SkillBuilder(backend, world, world).frames[0]
        for field in ("qpos", "mocap_pos", "mocap_quat"):
            raw[field] = raw[field].tolist()
        audit = backend.auditor.evaluate((raw,))
        scene_hash = scene_digest(backend.scene)
        write_json(folder / "initial-readback.json", {"frame": raw, "audit": audit, "scene_sha256": scene_hash})
        if audit["status"] != "passed":
            raise Rejected("initial_world_independent_audit_rejected", audit=audit)

        def init(state):
            for entity in (*state["modules"].values(), *state["vials"].values()):
                entity["position_evidence"] = "observed_sim"
            state.update(physical_state="verified", started_wall_utc=iso_now(), scene_sha256=scene_hash)
            if not state.get("control_requested"):
                state["status"] = "planning"

        event = self.store.mutate(run_id, "campaign.preflight.initial_readback", init, evidence="observed_sim")
        self.publish_frame(run_id, event["seq"], raw)

    def _recover_intent(self, run_id, plan, layout):
        intent = self.store.pending(run_id)
        if not intent:
            return True
        folder = self.run_dir(run_id)
        write_json(folder / "recovery" / f"{intent['transaction_id']}.json", intent)
        receipt_path = folder / "receipts" / f"{intent['transaction_id']}.json"
        if receipt_path.is_file():
            try:
                receipt = load_json(receipt_path)
                if receipt["intent"]["transaction_id"] != intent["transaction_id"]:
                    raise Rejected("readback_receipt_identity_mismatch")
                current = self.store.snapshot(run_id)
                self._commit_receipt(run_id, current, plan, layout, receipt)
                self.store.mutate(run_id, "campaign.recovery.readback_committed", lambda state: None,
                                  recovered_transaction_id=intent["transaction_id"], evidence="verified_sim")
                return True
            except (Rejected, KeyError, OSError, ValueError, TypeError) as exc:
                LOG.warning("Recovery receipt could not be validated for %s: %s", run_id, exc)
        self.store.interrupted(run_id, intent, "application_readback_uncertain_after_process_interruption")
        return False

    def _commit_receipt(self, run_id, before, plan, layout, receipt):
        intent = receipt["intent"]
        step = intent["step"]
        verified = receipt["audit"]["status"] == "passed"
        if not verified:
            raise Rejected("missing_verified_application_receipt", step_id=step["id"])
        relative = receipt["trajectory"]
        if relative:
            trajectory_path = self.run_dir(run_id) / relative
            if file_hash(trajectory_path) != receipt["trajectory_sha256"]:
                raise Rejected("applied_trajectory_digest_mismatch", step_id=step["id"])
        after = project_step(before, step, plan, layout, duration_s=receipt["duration_s"])
        after["motion_checkpoint"] = receipt["checkpoint"]
        after["physical_state"] = "verified"
        readback = receipt["pose_readback"]
        for entity in readback:
            if entity in after["vials"]:
                after["vials"][entity].update(position_evidence="verified_sim", last_readback=readback[entity])
            elif entity in after["modules"]:
                after["modules"][entity].update(position_evidence="verified_sim", last_readback=readback[entity])
            elif entity in after["caps"]:
                after["caps"][entity]["last_readback"] = readback[entity]
        vial_id = step.get("vial_id")
        where = (vial_location(after, vial_id) if vial_id else
                 after["modules"].get(step.get("module_id"), {}).get("location"))
        actor = "arm:L" if step["kind"] in {"aspirate", "dispense", "mix", "attach_tip", "eject_tip"} else "arm:R"
        if step["kind"] == "archive":
            actor = "runtime"
        source = None
        if step["kind"] in {"aspirate", "mix"}:
            source = vial_id
        elif step["kind"] == "dispense":
            source = step["tip_id"]
        elif step["kind"] == "relocate_module":
            source = before["modules"][step["module_id"]]["location"].get("dock_id")
        origin = before["device"].get("tip_source_id") if step["kind"] == "dispense" else None
        return self.store.commit_step(run_id, intent, after, EVENT_BY_SKILL[step["kind"]], evidence="verified_sim",
                                      trajectory=relative, trajectory_sha256=receipt["trajectory_sha256"],
                                      duration_s=receipt["duration_s"], readback=readback, audit=receipt["audit"],
                                      source_id=source, reagent_origin_id=origin,
                                      location=where, actor=actor, process_effect=chemical_effect(before, after, step))

    def _apply(self, run_id, item, plan, layout, backend):
        step = item.step
        before = self.store.snapshot(run_id)
        intent = self.store.begin_step(run_id, step, item.expected_revision)
        folder = self.run_dir(run_id)
        measured_frame = None

        def applied_frame(_data, frame):
            nonlocal measured_frame
            measured_frame = frame
            self.publish_frame(run_id, intent["event_seq"], frame, before["sim_time_s"] + frame["t_s"])

        try:
            if item.motion is None:
                vial = before["vials"][step["vial_id"]]
                if vial["position_evidence"] != "verified_sim":
                    raise Rejected("archive_requires_verified_vial_position", vial_id=vial["vial_id"])
                result = {"duration_s": 0.0, "checkpoint": before["motion_checkpoint"], "audit": {"status": "passed",
                          "kind": "archive_state_guard"}, "pose_readback": {}}
            else:
                result = backend.execute(item.motion, on_frame=applied_frame)
            if self.failure_after == step["id"]:
                raise OSError("Injected application/persistence interruption")
            raw = result.pop("trajectory", None)
            relative = checksum = None
            if raw is not None:
                raw.update(run_id=run_id, source="applied_mujoco_readback", transaction_id=intent["transaction_id"],
                           scene_sha256=before["scene_sha256"])
                relative = f"trajectories/{intent['transaction_id']}.json.gz"
                contents = gzip.compress((dumps(raw) + "\n").encode("utf-8"), compresslevel=3, mtime=0)
                checksum = sha256(contents).hexdigest()
                atomic_write(folder / relative, contents)
            receipt = {**result, "intent": intent, "trajectory": relative, "trajectory_sha256": checksum}
            write_json(folder / "receipts" / f"{intent['transaction_id']}.json", receipt)
            event = self._commit_receipt(run_id, before, plan, layout, receipt)
            if measured_frame is not None and event:
                self.publish_frame(run_id, event["seq"], measured_frame, event["sim_time_s"])
        except BaseException as exc:
            report = {"reason": getattr(exc, "reason", str(exc)), "details": getattr(exc, "details", {}),
                      "last_applied_frame": measured_frame, "intent": intent}
            try:
                write_json(folder / "interruptions" / f"{intent['transaction_id']}.json", report)
                if not (folder / "receipts" / f"{intent['transaction_id']}.json").is_file():
                    self.store.interrupted(run_id, intent, report["reason"], details=report["details"])
            except (OSError, sqlite3.Error):
                LOG.exception("Interrupted action could not write secondary evidence for %s", run_id)
            raise

    def run(self, run_id):
        with self.store.writer_slot() as available:
            if not available:
                LOG.info("Campaign store already has an active runtime: %s", run_id)
                return False
            self._run_owned(run_id)
            return True

    def _run_owned(self, run_id):
        from .audit_workers import CandidateAudits
        from .motion import MotionBackend, MotionRejected
        from .recording import scene_digest
        from .report import export_report

        try:
            plan, layout = self.store.definition(run_id)
            if not self._recover_intent(run_id, plan, layout) or not self._control_boundary(run_id):
                return
            before = self.store.snapshot(run_id)
            backend = MotionBackend(before["layout_id"])
            if backend.scene.layout != layout:
                raise Rejected("layout_definition_differs_from_run_snapshot")
            if before["physical_state"] == "uninitialised":
                self._initialise(run_id, plan, layout, backend)
            elif before.get("scene_sha256") not in {None, scene_digest(backend.scene)}:
                raise Rejected("scene_geometry_differs_from_run_snapshot")
            workers = min(plan["devices"]["planning"].get("audit_workers", 1), os.cpu_count() or 1)
            with CandidateAudits(backend, workers, scene_digest(backend.scene), self.store.directory / "audit-cache") as audits:
                while self._control_boundary(run_id):
                    try:
                        self._advance(run_id, plan, layout, backend, MotionRejected, audits)
                    except Rejected as exc:
                        if exc.reason != "control_pending":
                            raise
        except Exception as exc:
            if isinstance(exc, (Rejected, MotionRejected)):
                LOG.error("Campaign %s ended at %s", run_id, getattr(exc, "reason", str(exc)))
            else:
                LOG.exception("Campaign runtime interrupted for %s", run_id)
            state = self.store.snapshot(run_id)
            if state["status"] not in FINISHED and not self.store.pending(run_id):
                why = {"reason": getattr(exc, "reason", str(exc)), "details": getattr(exc, "details", {})}
                self.store.mutate(run_id, "campaign.failed", lambda world: world.update(
                    status="failed", ended_wall_utc=iso_now(), last_error=why), status="failed", **why)
        finally:
            if self.store.snapshot(run_id)["status"] in FINISHED:
                export_report(self.store, self.run_dir(run_id), run_id)

    def _advance(self, run_id, plan, layout, backend, motion_rejected, audits):
        before = self.store.snapshot(run_id)
        group, wake = ready_group(plan, before)
        if group is None and wake is None:
            verified = verify_world(before, plan)
            if not verified["passed"]:
                raise Rejected("campaign_accounting_audit_rejected", checks=verified)
            if not before["progress"]["relocations"]:
                raise Rejected("necessary_reconfiguration_witness_missing")

            def complete(world):
                if world.get("control_requested"):
                    raise Rejected("control_pending")
                world.update(status="completed", ended_wall_utc=iso_now(), phase="archive", verification=verified)

            self.store.mutate(run_id, "campaign.completed", complete, evidence="verified_sim", verification=verified)
            return
        if wake is not None:
            self._status(run_id, "waiting", "aging.waiting", ready_at_s=wake)

            def advance(world):
                if world.get("control_requested"):
                    raise Rejected("control_pending")
                pass_time(world, wake)
                world["world_revision"] += 1

            self.store.mutate(run_id, "clock.advance", advance, old_time_s=before["sim_time_s"], new_time_s=wake,
                              reason="no_ready_group_before_aging_boundary")
            return
        self._status(run_id, "planning", "layout.planning", group_id=group["id"], phase_id=group["phase"], candidate_method="B2")

        def candidate_progress(phase, record):
            if phase == "rejected":
                self.store.mutate(run_id, "layout.candidate_rejected", lambda state: None, status="rejected", candidate=record)
            else:
                event_kind = {"generated": "layout.candidate_generated", "skill_validated": "layout.skill_preflight_verified"}[phase]
                self.store.mutate(run_id, event_kind, lambda state: state.update(planning_progress=record),
                                  status="planning", candidate=record)

        route, decision = plan_group(before, group, plan, layout, backend, motion_rejected, audits=audits, progress=candidate_progress,
                                     check_control=lambda: self._check_control(run_id))
        self._status(run_id, "running", "layout.selected", decision=decision)
        for item in route:
            self._apply(run_id, item, plan, layout, backend)


def file_hash(path):
    with Path(path).open("rb") as stream:
        from hashlib import file_digest
        return file_digest(stream, "sha256").hexdigest()


def chemical_effect(before, after, step):
    if not step.get("vial_id"):
        return None
    vial_id = step["vial_id"]
    old, new = before["vials"][vial_id], after["vials"][vial_id]
    sample_id = new["sample_id"]
    effect = {"vial_volume_before_uL": old["liquid"]["volume_uL"], "vial_volume_after_uL": new["liquid"]["volume_uL"],
              "tip_volume_before_uL": before["inventory"]["tip_liquid"]["volume_uL"],
              "tip_volume_after_uL": after["inventory"]["tip_liquid"]["volume_uL"]}
    if sample_id:
        start = after["samples"][sample_id]["reaction_started_s"]
        if before["samples"][sample_id]["reaction_started_s"] is None and start is not None:
            update = after["samples"][sample_id]
            effect.update(reaction_started_s=start, ready_at_s=update["ready_at_s"], deadline_s=update["deadline_s"])
    return effect
