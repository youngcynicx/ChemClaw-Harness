from dataclasses import replace
import unittest

import numpy as np

from dynamic_skills import (compile_relocation, compile_skill, execute, held_dispense_probe, resolve_targets,
                            starting_frame, target_errors)
from harness_v02_specs import ACTIVE, DESTINATION, MIX, STOCK, initial_world
from rebuild_motion import Infeasible
from rebuild_scene import PlanningScene
from replay import read_timeline
from scene import Workcell
from skills_scene import SkillsScene
from spatial_api import Occupancy, Quality, SpatialError, StalePlan


class MotionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cell = Workcell(read_timeline())
        cls.scene = SkillsScene(cls.cell)
        cls.legacy = PlanningScene(cls.cell, "clear")

    def assert_complete(self, world, report):
        vial = world.modules[MIX].vials[DESTINATION]
        self.assertEqual(vial.volume_ul, 100)
        self.assertEqual(world.pipette_ul, 0)
        self.assertEqual([event["event"] for event in report["events"]],
                         ["vial_attached", "vial_seated", "virtual_dispense", "vial_attached", "vial_seated"])
        self.assertLessEqual(report["max_cartesian_sample_mm"], 5.0001)
        self.assertLessEqual(report["max_joint_step_deg"], 12.0001)
        self.assertGreaterEqual(report["min_nominal_joint_margin_deg"], 0)
        self.assertLessEqual(report["max_fk_error_mm"], .01)
        self.assertGreater(report["permitted_proxy_contacts"]["tip_in_open_neck"], 0)

    def test_full_chain_on_original_dock(self):
        world = initial_world(self.cell)
        _, report = execute(self.scene, world, compile_skill(self.scene, world))
        self.assert_complete(world, report)

    def test_dock_move_carries_vial_and_then_runs_chain(self):
        world = initial_world(self.cell)
        reference = resolve_targets(world, "chain")
        old_motion = compile_skill(self.scene, world)
        motion = compile_relocation(self.scene, self.legacy, world, "D1")
        rows, report = execute(self.scene, world, motion)
        self.assertEqual(report["status"], "verified_sim")
        self.assertEqual(world.occupancy["D0"].status, Occupancy.FREE)
        self.assertEqual(world.occupancy["D1"].status, Occupancy.SEATED)
        carry = [frame for _, frame, _ in rows if frame.carrier_held]
        self.assertGreater(len(carry), 50)
        for frame in carry:
            np.testing.assert_allclose(np.subtract(frame.vial, frame.module), (-.063, .031, .013), atol=1e-8)
        self.assertAlmostEqual(target_errors(reference[f"pick:{ACTIVE}"],
                                             world.resolve(MIX, f"pick:{ACTIVE}", "bench"))["target"], 227.4225, places=3)
        with self.assertRaises(StalePlan):
            execute(self.scene, world, old_motion)
        with self.assertRaisesRegex(Infeasible, "frozen target"):
            compile_skill(self.scene, world, fixed=reference)
        _, report = execute(self.scene, world, compile_skill(self.scene, world))
        self.assert_complete(world, report)

    def test_frozen_targets_pass_in_matching_layout(self):
        world = initial_world(self.cell)
        frozen = resolve_targets(world, "chain")
        _, report = execute(self.scene, world, compile_skill(self.scene, world, fixed=frozen))
        self.assert_complete(world, report)
        self.assertEqual(report["target_mode"], "frozen_D0")

    def test_standalone_dispense_after_docking(self):
        world = initial_world(self.cell, "D1")
        _, report = execute(self.scene, world, compile_skill(self.scene, world, "dispense"))
        self.assertEqual(world.modules[MIX].vials[ACTIVE].volume_ul, 100)
        self.assertEqual([e["event"] for e in report["events"]], ["virtual_dispense"])

    def test_standalone_pick_place_after_docking(self):
        world = initial_world(self.cell, "D1")
        _, report = execute(self.scene, world, compile_skill(self.scene, world, "pick-place"))
        self.assertEqual(world.modules[MIX].vials[DESTINATION].volume_ul, 0)
        self.assertEqual(report["events"][-1]["event"], "vial_seated")

    def test_layout_precondition_rejects_unavailable_dock(self):
        world = initial_world(self.cell)
        world.set_dock_use("D1", Occupancy.BLOCKED, "test obstruction")
        before = world.snapshot()
        with self.assertRaisesRegex(SpatialError, "D1 is blocked"):
            compile_relocation(self.scene, self.legacy, world, "D1")
        self.assertEqual(world.snapshot(), before)

    def test_held_dispense_is_an_actual_dual_arm_collision(self):
        world = initial_world(self.cell, "D1")
        before = world.snapshot()
        with self.assertRaisesRegex(Infeasible, r"collision .*wrist.* / .*wrist"):
            held_dispense_probe(self.scene, world)
        self.assertEqual(world.snapshot(), before)

    def test_vial_to_passenger_collision_is_screened_for_mocap_bodies(self):
        world = initial_world(self.cell, "D1")
        frame = starting_frame(self.scene, world, ACTIVE)
        fixture_position = np.add(frame.module, world.specs[MIX].slots["4"].xyz)
        with self.assertRaisesRegex(Infeasible, r"vial collision .*payload_vial_4"):
            self.scene.check_frame(replace(frame, vial=tuple(fixture_position)))

    def test_replay_rejects_even_small_unattached_vial_motion(self):
        world = initial_world(self.cell)
        motion = compile_skill(self.scene, world, "dispense")
        frame = motion.frames[1]
        wrong = replace(frame, vial=tuple(np.add(frame.vial, (.001, 0., 0.))))
        bad = replace(motion, frames=(motion.frames[0], wrong, *motion.frames[2:]))
        before = world.snapshot()
        with self.assertRaisesRegex(Infeasible, "without an attached"):
            execute(self.scene, world, bad)
        self.assertEqual(world.snapshot(), before)

    def test_stock_aspiration_target_is_estimated_and_vial_stays_capped(self):
        world = initial_world(self.cell)
        target = world.resolve(STOCK, "aspirate:A")
        self.assertEqual(target.quality, Quality.ESTIMATED)
        self.assertTrue(world.modules[STOCK].vials["A"].closed)
        self.assertIsNone(world.modules[STOCK].vials["A"].volume_ul)


if __name__ == "__main__":
    unittest.main()
