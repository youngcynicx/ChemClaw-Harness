"""Exercise durable idempotence, checkpoint boundaries and replay without hardware."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from chemclaw_v03.protocol import Rejected
from chemclaw_v03.runtime import Runtime, compile_campaign
from chemclaw_v03.store import EventStore, replay
from chemclaw_v03.world import project_step


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name)
        self.runtime = Runtime(self.path)
        self.request = {"layout_id": "grid", "profile": "mini"}
        self.run_id = self.runtime.create(self.request, "new-mini", start=False)["run_id"]
        self.store = self.runtime.store

    def test_idempotent_creation_and_control(self):
        self.assertEqual(self.runtime.create(self.request, "new-mini", start=False)["run_id"], self.run_id)
        with self.assertRaisesRegex(Rejected, "idempotency_payload_conflict"):
            self.runtime.create({**self.request, "profile": "full"}, "new-mini", start=False)
        with self.assertRaisesRegex(Rejected, "run_control_busy"):
            self.runtime.create(self.request, "other", start=False)
        ack = self.store.control(self.run_id, "pause", "pause-1")
        self.assertEqual(ack["status"], "pause_requested")
        self.assertEqual(ack, self.store.control(self.run_id, "pause", "pause-1"))
        self.assertFalse(self.runtime._control_boundary(self.run_id))
        resume = self.store.control(self.run_id, "resume", "resume-1")
        self.assertEqual(resume["status"], "recovering")
        self.assertTrue(self.runtime._control_boundary(self.run_id))
        self.assertEqual(self.store.snapshot(self.run_id)["status"], "running")
        self.assertEqual(replay(self.store.events(self.run_id)["events"]), self.store.snapshot(self.run_id))

    def test_pending_intent_survives_reopen_without_application(self):
        compiled, layout = self.store.definition(self.run_id)
        self.store.mutate(self.run_id, "campaign.started", lambda world: world.update(status="running"))
        first = compiled["steps"][0]
        before = self.store.snapshot(self.run_id)
        intent = self.store.begin_step(self.run_id, first, before["world_revision"])
        reopened = EventStore(self.path)
        self.assertEqual(reopened.pending(self.run_id)["transaction_id"], intent["transaction_id"])
        self.assertEqual(reopened.snapshot(self.run_id)["world_revision"], before["world_revision"])
        with self.assertRaisesRegex(Rejected, "unresolved_physical_intent"):
            reopened.begin_step(self.run_id, first, before["world_revision"])
        after = project_step(before, first, compiled, layout, duration_s=1)
        event = reopened.commit_step(self.run_id, intent, after, "test.projection.committed", evidence="planned")
        self.assertIsNotNone(event)
        self.assertIsNone(reopened.commit_step(self.run_id, intent, after, "test.projection.committed", evidence="planned"))
        self.assertEqual(reopened.snapshot(self.run_id)["done"], [first["id"]])
        with self.assertRaisesRegex(Rejected, "stale_plan"):
            reopened.begin_step(self.run_id, first, before["world_revision"])
        self.assertEqual(replay(reopened.events(self.run_id)["events"]), reopened.snapshot(self.run_id))

    def test_uncertain_application_stops_without_changing_ledger(self):
        compiled, layout = self.store.definition(self.run_id)
        self.store.mutate(self.run_id, "campaign.started", lambda world: world.update(status="running"))
        before = self.store.snapshot(self.run_id)
        self.store.begin_step(self.run_id, compiled["steps"][0], 0)
        self.assertFalse(self.runtime._recover_intent(self.run_id, compiled, layout))
        after = self.store.snapshot(self.run_id)
        self.assertEqual(after["status"], "stopped")
        self.assertEqual(after["physical_state"], "unknown")
        self.assertEqual(after["vials"], before["vials"])
        self.assertEqual(after["inventory"], before["inventory"])
        self.assertEqual(after["done"], [])

    def test_event_cursor_reports_gaps_and_exact_rebuild(self):
        self.store.mutate(self.run_id, "campaign.started", lambda world: world.update(status="running"))
        all_events = self.store.events(self.run_id)["events"]
        rest = self.store.events(self.run_id, after=1)
        self.assertEqual(rest["events"], all_events[1:])
        self.assertEqual(rest["last_event_seq"], 2)
        with self.assertRaisesRegex(Rejected, "event_sequence_discontinuity"):
            replay(rest["events"])
        self.assertEqual(replay(all_events), self.store.snapshot(self.run_id))

    def test_writer_slot_releases_and_excludes_concurrent_handles(self):
        other = EventStore(self.path)
        with self.store.writer_slot() as mine:
            self.assertTrue(mine)
            with other.writer_slot() as duplicate:
                self.assertFalse(duplicate)
        with other.writer_slot() as recovered:
            self.assertTrue(recovered)

    def test_mix_source_is_operated_vial_and_dispense_records_tip_origin(self):
        compiled, layout = self.store.definition(self.run_id)
        seed = self.store.snapshot(self.run_id)
        verify = {"aspirate": ("V-ZN-STOCK", None), "dispense": ("TIP-001", "V-ZN-STOCK"), "mix": ("V-W32", None)}
        for kind, (source_id, origin_id) in verify.items():
            step_index = next(i for i, step in enumerate(compiled["steps"]) if step["kind"] == kind)
            before = seed
            for step in compiled["steps"][:step_index]:
                before = project_step(before, step, compiled, layout, duration_s=1.)
            self.store.mutate(self.run_id, "test.projection.fixture", lambda world: world.update(before, status="running"))
            snapshot = self.store.snapshot(self.run_id)
            step = compiled["steps"][step_index]
            intent = self.store.begin_step(self.run_id, step, snapshot["world_revision"])
            readback = {"intent": intent, "audit": {"status": "passed", "kind": "unit_stub"}, "trajectory": None,
                        "trajectory_sha256": None, "checkpoint": None, "duration_s": 1., "pose_readback": {}}
            event = self.runtime._commit_receipt(self.run_id, snapshot, compiled, layout, readback)
            self.assertEqual(event["source_id"], source_id)
            self.assertEqual(event["reagent_origin_id"], origin_id)
