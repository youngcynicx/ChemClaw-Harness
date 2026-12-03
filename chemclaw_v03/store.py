"""Transactional campaign events and snapshots for the single local runtime writer."""

from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
from uuid import uuid4

from .protocol import Rejected


FINISHED = {"completed", "failed", "stopped"}
EVENT_SCHEMA = "chemclaw.campaign.event.v2"


def iso_now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def dumps(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))


def loads(value):
    return json.loads(value)


def delta(old, new):
    return {key: new[key] for key in new if key not in old or old[key] != new[key]}


def replay(events):
    rebuilt = {}
    previous, run_id = 0, None
    for event in events:
        if event["schema"] != EVENT_SCHEMA or event["seq"] != previous + 1 or (run_id and run_id != event["run_id"]):
            raise Rejected("event_sequence_discontinuity", seq=event["seq"])
        if not previous and event["kind"] != "campaign.created":
            raise Rejected("event_stream_missing_initial_state")
        rebuilt.update(event["changes"])
        if rebuilt["last_event_seq"] != event["seq"] or rebuilt["world_revision"] != event["world_revision"]:
            raise Rejected("event_snapshot_mismatch", seq=event["seq"])
        previous, run_id = event["seq"], event["run_id"]
    return rebuilt


class EventStore:
    def __init__(self, directory):
        self.directory = Path(directory).resolve()
        self.directory.mkdir(parents=True, exist_ok=True)
        self.path = self.directory / "campaign.sqlite3"
        with self.write() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS runs (
                    run_id TEXT PRIMARY KEY, created_at TEXT NOT NULL, compiled TEXT NOT NULL,
                    layout TEXT NOT NULL, snapshot TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS events (
                    run_id TEXT NOT NULL REFERENCES runs(run_id), seq INTEGER NOT NULL,
                    event TEXT NOT NULL, PRIMARY KEY (run_id, seq)
                );
                CREATE TABLE IF NOT EXISTS intents (
                    run_id TEXT NOT NULL REFERENCES runs(run_id), transaction_id TEXT NOT NULL,
                    step_id TEXT NOT NULL, attempt INTEGER NOT NULL, intent TEXT NOT NULL,
                    state TEXT NOT NULL CHECK (state IN ('pending', 'committed', 'interrupted')),
                    PRIMARY KEY (run_id, transaction_id), UNIQUE (run_id, step_id, attempt)
                );
                CREATE UNIQUE INDEX IF NOT EXISTS one_commit_per_step
                    ON intents(run_id, step_id) WHERE state = 'committed';
                CREATE TABLE IF NOT EXISTS commands (
                    scope TEXT NOT NULL, request_key TEXT NOT NULL, input TEXT NOT NULL, response TEXT NOT NULL,
                    PRIMARY KEY (scope, request_key)
                );
            """)

    def connect(self):
        db = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA synchronous=FULL")
        return db

    @contextmanager
    def writer_slot(self):
        """Prevent a CLI and workbench using the same store from both applying motion."""
        with (self.directory / ".campaign-writer.lock").open("a+b") as token:
            token.seek(0)
            if os.name == "nt":
                from msvcrt import LK_NBLCK, LK_UNLCK, locking

                def acquire():
                    locking(token.fileno(), LK_NBLCK, 1)

                def release():
                    locking(token.fileno(), LK_UNLCK, 1)
            else:
                from fcntl import LOCK_EX, LOCK_NB, LOCK_UN, flock

                def acquire():
                    flock(token, LOCK_EX | LOCK_NB)

                def release():
                    flock(token, LOCK_UN)
            try:
                acquire()
            except OSError as error:
                if not isinstance(error, (BlockingIOError, PermissionError)) and error.errno != 13:
                    raise
                yield False
                return
            try:
                yield True
            finally:
                release()

    @contextmanager
    def write(self):
        db = self.connect()
        try:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    @contextmanager
    def read(self):
        db = self.connect()
        try:
            yield db
        finally:
            db.close()

    @staticmethod
    def _snapshot(db, run_id):
        row = db.execute("SELECT snapshot FROM runs WHERE run_id=?", (run_id,)).fetchone()
        if row is None:
            raise Rejected("unknown_run", run_id=run_id)
        return loads(row[0])

    def snapshot(self, run_id):
        with self.read() as db:
            return self._snapshot(db, run_id)

    def definition(self, run_id):
        with self.read() as db:
            row = db.execute("SELECT compiled,layout FROM runs WHERE run_id=?", (run_id,)).fetchone()
            if row is None:
                raise Rejected("unknown_run", run_id=run_id)
            return loads(row[0]), loads(row[1])

    @staticmethod
    def _runs(db):
        rows = db.execute("SELECT created_at,snapshot FROM runs ORDER BY created_at DESC, run_id DESC")
        return [{**{key: snapshot[key] for key in ("run_id", "layout_id", "status", "protocol_id", "profile")},
                 "created_at": created_at} for created_at, value in rows for snapshot in (loads(value),)]

    def runs(self):
        with self.read() as db:
            return self._runs(db)

    def events(self, run_id, after=0, limit=None):
        with self.read() as db:
            db.execute("BEGIN")
            latest = self._snapshot(db, run_id)["last_event_seq"]
            suffix = " LIMIT ?" if limit is not None else ""
            params = (run_id, after, limit) if limit is not None else (run_id, after)
            rows = db.execute(f"SELECT event FROM events WHERE run_id=? AND seq>? ORDER BY seq{suffix}", params)
            return {"events": [loads(row[0]) for row in rows], "last_event_seq": latest}

    @staticmethod
    def _cached(db, scope, request_key, request):
        if not isinstance(request_key, str) or not request_key.strip() or len(request_key) > 160:
            raise Rejected("idempotency_key_required")
        row = db.execute("SELECT input,response FROM commands WHERE scope=? AND request_key=?", (scope, request_key)).fetchone()
        if row:
            if row[0] != dumps(request):
                raise Rejected("idempotency_payload_conflict")
            return loads(row[1])
        return None

    @staticmethod
    def _cache(db, scope, request_key, request, response):
        db.execute("INSERT INTO commands VALUES (?,?,?,?)", (scope, request_key, dumps(request), dumps(response)))

    @staticmethod
    def _append(db, old, new, kind, *, step=None, txn=None, attempt=1, status="committed", evidence=None, **details):
        seq = old.get("last_event_seq", 0) + 1
        new["last_event_seq"] = seq
        step = step or {}
        vial_id = step.get("vial_id")
        subject = vial_id or step.get("module_id") or step.get("tip_id") or step.get("sample_id")
        if vial_id and evidence == "verified_sim":
            sample = new["samples"].get(new["vials"][vial_id]["sample_id"])
            if sample:
                sample["last_event_seq"] = seq
        event = {"schema": EVENT_SCHEMA, "run_id": new["run_id"], "seq": seq,
                 "world_revision": new["world_revision"], "sim_time_s": new["sim_time_s"], "wall_time_utc": iso_now(),
                 "phase_id": step.get("phase", new.get("phase")), "step_id": step.get("id"), "attempt": attempt,
                 "transaction_id": txn or str(uuid4()), "kind": kind, "actor": details.pop("actor", "runtime"),
                 "subject_id": subject, "source_id": details.pop("source_id", None), "volume_uL": step.get("volume_uL"),
                 "location": details.pop("location", None), "evidence": evidence, "status": status,
                 **details, "changes": delta(old, new)}
        db.execute("INSERT INTO events VALUES (?,?,?)", (new["run_id"], seq, dumps(event)))
        db.execute("UPDATE runs SET snapshot=? WHERE run_id=?", (dumps(new), new["run_id"]))
        return event

    def create(self, request_key, request, compiled, layout, initial):
        with self.write() as db:
            cached = self._cached(db, "create", request_key, request)
            if cached:
                return cached, False
            active = next((run for run in self._runs(db) if run["status"] not in FINISHED), None)
            if active:
                raise Rejected("run_control_busy", active_run_id=active["run_id"], status=active["status"])
            run_id = initial["run_id"]
            db.execute("INSERT INTO runs VALUES (?,?,?,?,?)", (run_id, iso_now(), dumps(compiled), dumps(layout), dumps(initial)))
            self._append(db, {}, initial, "campaign.created", protocol_id=compiled["protocol_id"], layout_id=initial["layout_id"])
            response = {"run_id": run_id, "status": initial["status"], "last_event_seq": initial["last_event_seq"]}
            self._cache(db, "create", request_key, request, response)
            return response, True

    def mutate(self, run_id, kind, update, **specific):
        with self.write() as db:
            old, new = self._snapshot(db, run_id), self._snapshot(db, run_id)
            update(new)
            return self._append(db, old, new, kind, **specific)

    def control(self, run_id, action, request_key):
        allowed = {"pause": {"queued", "planning", "running", "waiting", "recovering", "pause_requested", "paused"},
                   "resume": {"paused", "pause_requested", "recovering"},
                   "stop": {"queued", "planning", "running", "waiting", "recovering", "pause_requested", "paused", "stop_requested"}}
        if not isinstance(action, str) or action not in allowed:
            raise Rejected("unknown_run_control", action=action)
        with self.write() as db:
            request = {"action": action}
            cached = self._cached(db, run_id, request_key, request)
            if cached:
                return cached
            old = self._snapshot(db, run_id)
            if old["status"] not in allowed[action]:
                raise Rejected("control_not_permitted", action=action, current_status=old["status"])
            if action == "pause" and old["status"] == "paused":
                response = {"run_id": run_id, "status": "paused", "last_event_seq": old["last_event_seq"]}
            else:
                new = {**old, "control_requested": action, "status": {"pause": "pause_requested", "stop": "stop_requested",
                                                                       "resume": "recovering"}[action]}
                event = self._append(db, old, new, f"control.{action}.requested", actor="workbench", status="requested")
                response = {"run_id": run_id, "status": new["status"], "last_event_seq": event["seq"]}
            self._cache(db, run_id, request_key, request, response)
            return response

    def retry(self, run_id, request_key):
        """Resume a failed plan from the last committed, known physical checkpoint."""
        request = {"action": "retry_failed_plan"}
        with self.write() as db:
            cached = self._cached(db, run_id, request_key, request)
            if cached:
                return cached
            old = self._snapshot(db, run_id)
            pending = db.execute("SELECT 1 FROM intents WHERE run_id=? AND state='pending'", (run_id,)).fetchone()
            if (old["status"] != "failed" or old.get("physical_state") != "verified"
                    or not old.get("scene_sha256") or pending):
                raise Rejected("retry_requires_a_known_committed_checkpoint", status=old["status"])
            occupied = next((other for other in self._runs(db) if other["run_id"] != run_id and other["status"] not in FINISHED), None)
            if occupied:
                raise Rejected("run_control_busy", active_run_id=occupied["run_id"])
            new = {**old, "status": "queued", "last_error": None, "ended_wall_utc": None, "current_step": None}
            event = self._append(db, old, new, "campaign.retry_from_checkpoint", verified_revision=old["world_revision"],
                                 previous_failure=old["last_error"])
            response = {"run_id": run_id, "status": new["status"], "last_event_seq": event["seq"]}
            self._cache(db, run_id, request_key, request, response)
            return response

    def begin_step(self, run_id, step, world_revision):
        with self.write() as db:
            old = self._snapshot(db, run_id)
            if old["world_revision"] != world_revision or step["id"] in old["done"]:
                raise Rejected("stale_plan", planned_revision=world_revision, current_revision=old["world_revision"])
            if old.get("control_requested") or old["status"] != "running":
                raise Rejected("control_pending", current_status=old["status"])
            if db.execute("SELECT 1 FROM intents WHERE run_id=? AND state='pending'", (run_id,)).fetchone():
                raise Rejected("unresolved_physical_intent")
            found, = db.execute("SELECT max(attempt) FROM intents WHERE run_id=? AND step_id=?", (run_id, step["id"])).fetchone()
            attempt = (found or 0) + 1
            txn = str(uuid4())
            intent = {"step": step, "world_revision": world_revision, "transaction_id": txn, "attempt": attempt}
            db.execute("INSERT INTO intents VALUES (?,?,?,?,?,?)", (run_id, txn, step["id"], attempt, dumps(intent), "pending"))
            new = {**old, "current_step": step, "phase": step["phase"]}
            evt = self._append(db, old, new, "skill.intent", step=step, txn=txn, attempt=attempt, status="intent")
            return {**intent, "event_seq": evt["seq"]}

    def pending(self, run_id):
        with self.read() as db:
            row = db.execute("SELECT intent FROM intents WHERE run_id=? AND state='pending'", (run_id,)).fetchone()
            return loads(row[0]) if row else None

    def interrupted(self, run_id, intent, reason, *, details=None, status="stopped"):
        with self.write() as db:
            txn = intent["transaction_id"]
            db.execute("UPDATE intents SET state='interrupted' WHERE run_id=? AND transaction_id=? AND state='pending'", (run_id, txn))
            old = self._snapshot(db, run_id)
            new = {**old, "status": status, "last_error": {"reason": reason, "details": details or {}},
                   "control_requested": None, "physical_state": "unknown"}
            return self._append(db, old, new, "skill.interrupted", step=intent["step"], txn=txn,
                                attempt=intent["attempt"], status="unknown", reason=reason, details=details or {})

    def commit_step(self, run_id, intent, after, kind, **details):
        txn = intent["transaction_id"]
        with self.write() as db:
            row = db.execute("SELECT state,intent FROM intents WHERE run_id=? AND transaction_id=?", (run_id, txn)).fetchone()
            if not row:
                raise Rejected("missing_application_intent", transaction_id=txn)
            if row[0] == "committed":
                return None
            recorded = loads(row[1])
            if row[0] != "pending" or any(intent[k] != recorded[k] for k in recorded):
                raise Rejected("application_intent_mismatch", transaction_id=txn)
            old = self._snapshot(db, run_id)
            if old["world_revision"] != intent["world_revision"] or after["world_revision"] != old["world_revision"] + 1:
                raise Rejected("stale_readback_commit", transaction_id=txn)
            after = {**after, "control_requested": old.get("control_requested"), "status": old["status"], "current_step": None}
            db.execute("UPDATE intents SET state='committed' WHERE run_id=? AND transaction_id=?", (run_id, txn))
            return self._append(db, old, after, kind, step=intent["step"], txn=txn, attempt=intent["attempt"], **details)
