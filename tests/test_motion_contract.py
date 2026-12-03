"""A mechanically interrupted v0.3 skill keeps its applied prefix and geometry."""

from dataclasses import replace
import unittest

import numpy as np

from chemclaw_v03.motion import MotionBackend, MotionInterrupted, MotionRejected
from chemclaw_v03.protocol import compile_protocol
from chemclaw_v03.world import initial_world, physical_registry, project_step


class TipMotionContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine = MotionBackend("grid")
        cls.protocol = compile_protocol(profile="mini")
        cls.layout = cls.engine.scene.layout
        cls.start = initial_world("test-tip-mount", cls.protocol, "grid", cls.layout, physical_registry())
        cls.step = {"id": "test-tip-mount", "phase": "working", "kind": "attach_tip", "tip_id": "TIP-001"}
        cls.finish = project_step(cls.start, cls.step, cls.protocol, cls.layout)
        cls.candidate = cls.engine.generate(cls.step, cls.start, cls.finish)

    def test_unvalidated_candidate_cannot_apply(self):
        with self.assertRaisesRegex(MotionRejected, "no accepted independent"):
            self.engine.execute(self.candidate)

    def test_resume_matches_applied_mount_checkpoint(self):
        plan = self.engine.validate(self.candidate)
        changed = replace(plan, frames=(dict(plan.frames[0], phase="different"), *plan.frames[1:]))
        with self.assertRaisesRegex(MotionRejected, "trajectory changed"):
            self.engine.execute(changed)

        def interrupt_at_attach(_, frame):
            if frame.get("mark", {}).get("kind") == "tip_attached":
                raise StopIteration

        with self.assertRaises(MotionInterrupted) as interrupted:
            self.engine.execute(plan, interrupt_at_attach)
        record = interrupted.exception.details
        self.assertEqual("tip_attached", record["applied_mark"]["kind"])
        self.assertEqual("L_flange_body", record["checkpoint"]["attachments"]["TIP-001"]["anchor_body"])

        with self.assertRaisesRegex(MotionRejected, "requires the applied prefix"):
            self.engine.execute(plan, resume=dict(record, applied_prefix=[]))
        resumed_marks = []

        def collect_after_resume(_, frame):
            if "mark" in frame:
                resumed_marks.append(frame["mark"]["kind"])

        applied = self.engine.execute(plan, collect_after_resume, resume=record)
        self.assertEqual("passed", applied["audit"]["status"])
        self.assertEqual("applied_identity_matches_dense_preflight", applied["audit"]["applied_proof"])
        self.assertEqual("verified_sim", applied["pose_readback"]["TIP-001"]["evidence"])
        marks = [row["mark"]["kind"] for row in applied["trajectory"]["frames"] if "mark" in row]
        self.assertEqual(["tip_attached"], marks)
        self.assertEqual([], resumed_marks)
        self.assertIsNone(self.start["device"]["tip_id"])

    def test_d3_ligand_approach_uses_continuous_pipette_yaw(self):
        open_ligand = {"id": "test-open-ligand", "phase": "working", "kind": "open_vial",
                       "vial_id": "V-L-STOCK", "allow_open_vial_transport": True}
        opened = project_step(self.start, open_ligand, self.protocol, self.layout)
        opened["motion_checkpoint"] = self.engine.generate(open_ligand, self.start, opened).checkpoint
        mounted = project_step(opened, self.step, self.protocol, self.layout)
        mounted["motion_checkpoint"] = self.engine.generate(self.step, opened, mounted).checkpoint
        draw = {"id": "test-draw-ligand", "phase": "working", "kind": "aspirate",
                "tip_id": "TIP-001", "vial_id": "V-L-STOCK", "volume_uL": 100}
        after_draw = project_step(mounted, draw, self.protocol, self.layout)
        route = self.engine.generate(draw, mounted, after_draw)
        wrist = self.engine.scene.arm_qpos["L"][5]
        angles = np.rad2deg([frame["qpos"][wrist] for frame in route.frames])
        self.assertLessEqual(float(np.max(np.abs(np.diff(angles)))), 12.0)
        self.assertLessEqual(float(np.max(np.abs(angles))), 172.0 + 1e-8)
        self.assertAlmostEqual(angles[0], angles[-1], places=5)
