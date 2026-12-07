"""Persist a laboratory job and advance it through the deterministic gates."""

from collections import defaultdict
import json
from pathlib import Path
import re
import sqlite3
from uuid import uuid4

from chemclaw_v032.protocol import Rejected, load_json
from chemclaw_v032.runtime import Runtime, write_json
from chemclaw_v032.store import EventStore, dumps, iso_now

from .agent import MAX_REQUEST, resolve_experiment_requirements, structured_request
from .model_gateway import GatewayError, gateway
from . import simulation as sim


STATIC_ARTIFACTS = ("request.json", "experiment_plan.json", "compiled_protocols.json", "agent_trace.jsonl", "events.jsonl",
                    "samples.csv", "inventory.csv", "audit.json", "report.html", "timeline_sync.json",
                    "recordings/overview_clean.mp4", "recordings/overhead_clean.mp4", "recordings/web_feedback.mp4")


TOOL_EVIDENCE = {"resolve_experiment_requirements": "resolved_request.json", "validate_plan": "experiment_plan.json",
                 "execute_simulation": "simulation/campaign.sqlite3", "resume_simulation": "simulation/campaign.sqlite3",
                 "verify_results": "simulation/runs/", "render_recordings": "timeline_sync.json",
                 "generate_experiment_report": "report.html"}


class Job:
    def __init__(self, folder, *, config=None, audit_cache=None):
        self.folder = folder
        self.config = config
        self.audit_cache = audit_cache
        self.trace = folder / "agent_trace.jsonl"
        self.model = None

    @classmethod
    def create(cls, root, request, *, size=(1280, 800), **options):
        if isinstance(request, str):
            if not request.strip() or len(request) > MAX_REQUEST:
                raise Rejected("invalid_natural_language_request")
            request = {"text": request}
        else:
            request = {"resolved": structured_request(request)}
        if (len(size) != 2 or any(type(x) is not int or x % 2 for x in size)
                or not 640 <= size[0] <= 1920 or not 400 <= size[1] <= 1080):
            raise Rejected("invalid_recording_dimensions")
        path = Path(root) / f"AGT-{uuid4().hex[:16].upper()}"
        path.mkdir(parents=True)
        job = cls(path, **options)
        write_json(path / "request.json", {**request, "mode": "mujoco_offline", "recording_size": list(size)})
        job.phase("USER_REQUEST", status="queued")
        return job

    @classmethod
    def open(cls, root, run_id, **options):
        if not isinstance(run_id, str) or not re.fullmatch(r"AGT-[A-F0-9]{16}", run_id):
            raise Rejected("invalid_agent_run_id")
        folder = Path(root) / run_id
        if not folder.resolve().is_relative_to(Path(root).resolve()) or not (folder / "request.json").is_file():
            raise Rejected("unknown_agent_run")
        return cls(folder, **options)

    def emit(self, kind, **data):
        with self.trace.open("a", encoding="utf-8") as stream:
            stream.write(dumps({"time_utc": iso_now(), "kind": kind, **data}) + "\n")

    def phase(self, stage, *, status="running", **data):
        record = {"run_id": self.folder.name, "stage": stage, "status": status, "updated_utc": iso_now(), **data}
        self.emit("stage", **record)
        write_json(self.folder / "status.json", record)
        return record

    def call(self, tool, call, *args, **kwargs):
        self.emit("tool", tool=tool, status="running")
        try:
            result = call(*args, **kwargs)
        except (Rejected, GatewayError) as exc:
            self.emit("tool", tool=tool, status="failed", reason=getattr(exc, "reason", str(exc)))
            raise
        evidence = TOOL_EVIDENCE.get(tool)
        if tool == "resolve_experiment_requirements" and result["status"] != "ready":
            evidence = None
        self.emit("tool", tool=tool, status="ok", evidence=evidence)
        return result

    def status(self, *, detail=False):
        data = load_json(self.folder / "status.json")
        if detail:
            plan = self.folder / "experiment_plan.json"
            with self.trace.open(encoding="utf-8") as stream:
                from collections import deque

                lines = deque(stream, maxlen=24)
            data.update(trace=[json.loads(line) for line in lines if line.endswith("\n")],
                        plan=load_json(plan) if plan.is_file() else None,
                        simulation=sim.query_run_status(self.folder / "simulation"),
                        recordings_progress=self._recordings_progress(),
                        artifacts=[name for name in (*STATIC_ARTIFACTS, self.folder.name + ".zip")
                                   if (self.folder / name).is_file()
                                   and (not name.startswith("recordings/") or data["status"] == "completed")])
        return data

    def _recordings_progress(self):
        directory = self.folder / "recordings"
        progress = {}
        for name in ("overview_clean", "overhead_clean", "web_feedback"):
            finished = directory / (name + ".mp4")
            encoding = directory / (name + ".encoding.mp4")
            if finished.is_file():
                progress[name] = "encoded"
            elif encoding.is_file():
                progress[name] = "encoding"
        return progress

    def _resolve(self, inputs):
        record = self.folder / "resolved_request.json"
        if record.is_file():
            return {"status": "ready", "request": structured_request(load_json(record))}
        if "resolved" in inputs:
            result = {"status": "ready", "request": structured_request(inputs["resolved"])}
        else:
            self.model = gateway(self.config)
            result = self.call("resolve_experiment_requirements", resolve_experiment_requirements,
                               inputs["text"], self.model, self.emit)
        if result["status"] == "ready":
            write_json(record, result["request"])
        return result

    def _prepare(self, resolved):
        self.phase("REQUIREMENTS_RESOLVED", decision=resolved)
        frozen, plans, layout, world, observation = self.call("compile_protocol", sim.compile_protocol, resolved)
        self.phase("PROTOCOL_COMPILED")
        campaign = self.call("plan_campaign", sim.plan_campaign, plans)
        self.phase("CAMPAIGN_PLANNED", layout=layout["layout_id"])
        workspace = self.call("plan_workspace", sim.plan_workspace, layout, world, observation)
        self.phase("WORKSPACE_PLANNED", layout=workspace["layout_id"])
        validation = self.call("validate_plan", sim.validate_plan, workspace)
        validated = {"request": resolved, "campaign": campaign, "workspace": workspace, "validation": validation,
                         "simulation_definition": frozen, "compiled_protocols": "compiled_protocols.json"}
        write_json(self.folder / "compiled_protocols.json", plans)
        write_json(self.folder / "experiment_plan.json", validated)
        self.phase("PREFLIGHT_PASSED", evidence="experiment_plan.json")
        return validated

    def _usage(self):
        tokens, costs, calls = defaultdict(int), defaultdict(float), 0
        for line in self.trace.read_text(encoding="utf-8").splitlines():
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if entry["kind"] != "model_call":
                continue
            calls += 1
            usage = entry.get("usage", {})
            for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
                if key in usage:
                    tokens[key] += usage[key]
            if "provider_reported_cost" in usage:
                costs[usage.get("currency", "provider_unspecified")] += usage["provider_reported_cost"]
        return {"calls": calls, "tokens": dict(tokens), "provider_reported_costs": dict(costs)}

    def _failure_action(self, reason):
        """Let the model recommend a bounded, read-only recovery response."""
        if self.model is None:
            return None
        try:
            decision = self.model.complete(
                'Return only {"action":"report_failure"} or {"action":"review_checkpoint"}. '
                'Recommend checkpoint review only for interrupted simulation.',
                {"reason": reason, "stage": self.status()["stage"]}, self.emit)
            action = decision.get("action")
            if set(decision) == {"action"} and action in ("report_failure", "review_checkpoint"):
                return action
        except GatewayError as exc:
            self.emit("recovery_advice_unavailable", reason=exc.code)
        return None

    def process(self, *, run=True, resume=False):
        with EventStore(self.folder / "control").writer_slot() as acquired:
            if not acquired:
                raise Rejected("run_control_busy")
            previous = self.status()
            if previous["status"] == "completed":
                return previous
            inputs = load_json(self.folder / "request.json")
            simulation_dir = self.folder / "simulation"
            runtime, verification = None, {"status": "unverified"}
            try:
                result = self._resolve(inputs)
                if result["status"] != "ready":
                    return self.phase("USER_REQUEST", status=result["status"], reason=result["reason"], model_usage=self._usage())
                path = self.folder / "experiment_plan.json"
                if resume and path.is_file():
                    plan = load_json(path)
                    if (plan["request"] != result["request"] or plan["validation"]["status"] != "passed"
                            or plan["simulation_definition"] != sim.simulation_definition(result["request"])):
                        raise Rejected("resume_plan_mismatch")
                    if not (simulation_dir / "campaign.sqlite3").is_file():
                        plan = self._prepare(result["request"])
                else:
                    plan = self._prepare(result["request"])
                if not run:
                    return self.phase("PREFLIGHT_PASSED", status="planned", evidence="experiment_plan.json", model_usage=self._usage())
                self.phase("SIMULATION_RUNNING")
                runtime = Runtime(simulation_dir, audit_cache=self.audit_cache)
                result = self.call("resume_simulation" if resume else "execute_simulation", sim.execute_simulation,
                                   runtime, plan["simulation_definition"], self.folder.name, resume=resume)
                group = result if "group" in plan["simulation_definition"] else None
                if result["status"] != "completed":
                    member_failures = sim.query_run_status(simulation_dir)["members"]
                    reasons = [m["last_error"] for m in member_failures if m["last_error"]]
                    code = reasons[-1]["reason"] if reasons else f"simulation_{result['status']}"
                    raise Rejected(code, member_status=[m["status"] for m in member_failures])
                verification = self.call("verify_results", sim.verify_results, runtime, group)
                self.phase("RESULTS_VERIFIED", members=verification["members"])
                media = self.call("render_recordings", sim.render_recordings, runtime, self.folder, group,
                                  size=inputs["recording_size"], emit=self.emit)
                self.phase("RECORDING_RENDERED", recordings=media)
                self.call("generate_experiment_report", sim.generate_experiment_report,
                          runtime, self.folder, verification, status="completed")
                self.emit("tool", tool="export_run_artifacts", status="running")
                completion = {"run_id": self.folder.name, "stage": "COMPLETED", "status": "completed",
                              "updated_utc": iso_now(), "archive": self.folder.name + ".zip", "recordings": media,
                              "verified_members": list(verification["members"]), "model_usage": self._usage()}
                terminal = {"time_utc": completion["updated_utc"], "kind": "stage", **completion}
                sim.export_run_artifacts(self.folder, final_status=completion, final_trace=terminal)
                self.emit("stage", **completion)
                write_json(self.folder / "status.json", completion)
                return completion
            except KeyboardInterrupt:
                stage = self.status()["stage"]
                members = sim.query_run_status(simulation_dir)["members"] if runtime else []
                state = "partial" if any(m["progress"]["completed_steps"] or m["progress"]["relocations"]
                                         for m in members) else "failed"
                self.phase(stage, status=state, reason="interrupted_by_operator", model_usage=self._usage())
                raise
            except (Rejected, GatewayError, ValueError, OSError, RuntimeError, sqlite3.Error,
                    KeyError, TypeError, ImportError) as exc:
                stage = self.status()["stage"]
                reason = getattr(exc, "reason", getattr(exc, "code", type(exc).__name__))
                analysis = self._failure_action(reason) if isinstance(exc, Rejected) and stage != "USER_REQUEST" else None
                details = getattr(exc, "details", {})
                if not isinstance(exc, (Rejected, GatewayError)):
                    # Never place paths, headers or exception bodies from a provider in the decision journal.
                    self.emit("execution_error", error_type=type(exc).__name__)
                    if stage == "RESULTS_VERIFIED":
                        reason = "recording_generation_failed"
                status = "failed"
                if runtime and runtime.store.runs():
                    samples = sim.query_run_status(simulation_dir)["members"]
                    status = "partial" if any(m["progress"]["completed_steps"] or m["progress"]["relocations"]
                                              for m in samples) else "failed"
                    try:
                        sim.generate_experiment_report(runtime, self.folder, verification, status=status)
                    except (OSError, Rejected):
                        self.emit("report_unavailable")
                elif reason.startswith("insufficient_") or reason == "group_resource_preflight_blocked":
                    status = "needs_input"
                return self.phase(stage, status=status, reason=reason, details=details, recovery_advice=analysis,
                                  model_usage=self._usage())

    def export(self):
        with EventStore(self.folder / "control").writer_slot() as acquired:
            if not acquired:
                raise Rejected("run_control_busy")
            status = self.status()
            if status["status"] == "completed":
                archive = self.folder / status["archive"]
                if archive.is_file():
                    return archive
            return sim.export_run_artifacts(self.folder)
