import unittest
from math import pi

import numpy as np

from spatial_api import (ArmFrames, DockSpec, ModuleInstance, ModuleSpec, Occupancy, OperationSpec, Pose,
                         PositionStatus, Quality, SourcedPose, SpatialError, StalePlan, Vial, WorldState)


def known(pose):
    return SourcedPose(pose, Quality.KNOWN, "test definition")


class SpatialTests(unittest.TestCase):
    def setUp(self):
        self.bench = Pose.yaw(pi / 2, (1., 2., 0.))
        self.base = Pose.yaw(-pi / 2, (.2, .3, .4))
        seat = known(Pose((0., 0., .01)))
        docks = (DockSpec("D0", "keyed", known(self.bench), seat),
                 DockSpec("D1", "keyed", known(self.bench @ Pose.yaw(pi / 2, (.2, .1, 0.))), seat))
        arm = ArmFrames(known(self.base), known(Pose((0., 0., .25))), known(Pose((.2, 0., .1))))
        operation = OperationSpec("L", Pose((.04, .02, .1)), Pose((.04, .02, .05)),
                                  Pose((.04, .02, .12)), Quality.ESTIMATED, "test target")
        self.spec = ModuleSpec("rack", "rack_2ml.stl", {"dispense": operation},
                               {"a": Pose(), "b": Pose((.05, 0., 0.))}, "keyed", vial_capacity_ul=2000)
        self.world = WorldState(known(self.bench), {"L": arm}, [self.spec], docks, pipette_ul=100,
                                initially_empty_docks=("D0", "D1"))
        self.instance = ModuleInstance("m", "rack", known(self.bench @ seat.pose), PositionStatus.VERIFIED_SIM,
                                       "D0", vials={"a": Vial("v", False, 0)})
        self.world.register(self.instance)

    def test_pose_inverse_and_parent_first_order(self):
        transform = self.bench @ Pose((.1, 0., .03))
        np.testing.assert_allclose(transform.xyz, (1., 2.1, .03), atol=1e-12)
        item = (.04, -.02, .1)
        np.testing.assert_allclose(transform.inverse().point(transform.point(item)), item, atol=1e-12)

    def test_invalid_pose_rejects_reflection_and_nonfinite_translation(self):
        with self.assertRaises(SpatialError):
            Pose(rotation=((-1., 0., 0.), (0., 1., 0.), (0., 0., 1.)))
        with self.assertRaises(SpatialError):
            Pose((0., float("nan"), 0.))

    def test_tool_offset_is_in_flange_coordinates(self):
        world_tool = self.world.world_from("tool:L").pose
        base_tool = self.world.transform("base:L", "tool:L").pose
        np.testing.assert_allclose(base_tool.xyz, (.2, 0., .35), atol=1e-12)
        np.testing.assert_allclose(world_tool.xyz, self.base.point(base_tool.xyz), atol=1e-12)

    def test_module_operation_at_same_pose_in_world_base_and_bench(self):
        target = self.world.resolve("m", "dispense")
        base_target = self.world.resolve("m", "dispense", "base:L")
        bench_target = self.world.resolve("m", "dispense", "bench")
        np.testing.assert_allclose(target.target.xyz, self.base.point(base_target.target.xyz), atol=1e-12)
        np.testing.assert_allclose(bench_target.target.xyz, (.04, .02, .06), atol=1e-12)
        self.assertEqual(target.quality, Quality.ESTIMATED)

    def test_keyed_installation_rejects_flip_and_accepts_equivalent_yaw(self):
        with self.assertRaisesRegex(SpatialError, "keyed"):
            self.world.plan_docking("m", "D1", pi)
        rotated, stamp = self.world.plan_docking("m", "D1", 2 * pi)
        self.world.commit_docking(stamp, "m", "D1", rotated.pose, 2 * pi)
        x, y, z = self.world.resolve("m", "dispense", "bench").target.xyz
        np.testing.assert_allclose((x, y, z), (.18, .14, .06), atol=1e-12)
        np.testing.assert_allclose(self.world.resolve("m", "dispense", "bench").target.rotation,
                                   Pose.yaw(pi / 2).rotation, atol=1e-12)
        self.assertEqual(self.world.occupancy["D0"].status, Occupancy.FREE)
        self.assertEqual(self.world.occupancy["D1"].holder, "m")
        with self.assertRaises(StalePlan):
            self.world.require_current(stamp)

    def test_dock_geometry_unknown_blocks_pose_resolution(self):
        unknown = SourcedPose(None, Quality.UNKNOWN, "future calibration")
        dock = DockSpec("U", "keyed", unknown, known(Pose()))
        w = WorldState(known(self.bench), {}, [self.spec], [dock], initially_empty_docks=("U",))
        w.register(ModuleInstance("m", "rack", known(Pose()), PositionStatus.OBSERVED))
        with self.assertRaisesRegex(SpatialError, "unknown geometry"):
            w.plan_docking("m", "U")

    def test_dock_status_update_invalidates_old_plans(self):
        old = self.world.resolve("m", "dispense")
        self.world.set_dock_use("D1", Occupancy.BLOCKED, "obstruction")
        with self.assertRaises(StalePlan):
            self.world.require_current(old.stamp)
        with self.assertRaisesRegex(SpatialError, "blocked"):
            self.world.plan_docking("m", "D1")
        self.assertEqual(self.world.occupancy["D0"].status, Occupancy.SEATED)

    def test_dock_occupancy_without_a_fact_is_unknown(self):
        w = WorldState(known(self.bench), {}, [self.spec], [self.world.docks["D1"]])
        w.register(ModuleInstance("m", "rack", known(Pose()), PositionStatus.OBSERVED))
        with self.assertRaisesRegex(SpatialError, "D1 is unknown"):
            w.plan_docking("m", "D1")

    def test_lost_pose_releases_seat_to_unknown_and_rejects_resolution(self):
        stamp = self.world.stamp
        self.world.record_module_pose("m", SourcedPose(None, Quality.UNKNOWN, "lost source"), PositionStatus.UNKNOWN)
        self.assertEqual(self.world.occupancy["D0"].status, Occupancy.UNKNOWN)
        with self.assertRaisesRegex(SpatialError, "no current"):
            self.world.resolve("m", "dispense")
        with self.assertRaises(StalePlan):
            self.world.require_current(stamp)

    def test_out_of_tolerance_readback_has_no_partial_commit(self):
        seat, stamp = self.world.plan_docking("m", "D1")
        wrong = Pose(np.add(seat.pose.xyz, (.001, 0., 0.)), seat.pose.rotation)
        before = self.world.snapshot()
        with self.assertRaisesRegex(SpatialError, "readback"):
            self.world.commit_docking(stamp, "m", "D1", wrong)
        self.assertEqual(before, self.world.snapshot())

    def test_inventory_transfer_conserves_volume_and_revision(self):
        stamp = self.world.stamp
        self.world.commit_vial(stamp, "m", "a", "b", "v", 100)
        self.assertEqual((self.world.pipette_ul, self.world.modules["m"].vials["b"].volume_ul), (0, 100))
        with self.assertRaises(StalePlan):
            self.world.commit_vial(stamp, "m", "a", "b", "v", 100)

    def test_stamp_belongs_to_one_world_even_at_the_same_revision(self):
        other = WorldState(known(self.bench), {}, [], [])
        w = WorldState(known(self.bench), {}, [], [])
        with self.assertRaises(StalePlan):
            w.require_current(other.stamp)


if __name__ == "__main__":
    unittest.main()
