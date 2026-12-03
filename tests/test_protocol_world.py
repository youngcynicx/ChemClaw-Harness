"""Verify the PRD fixture and state guards independently of MuJoCo or the web."""

from copy import deepcopy
from fractions import Fraction
import unittest

from chemclaw_v03.planning import geometry_candidates, ready_group
from chemclaw_v03.protocol import Rejected, compile_protocol, strokes
from chemclaw_v03.runtime import compile_campaign
from chemclaw_v03.world import cap_closed, liquid, portion
from chemclaw_v03.world import pass_time, project_step, total, verify_world


class Fixture(unittest.TestCase):
    def setUp(self):
        self.plan, self.layout, self.world = compile_campaign({"profile": "full", "layout_id": "grid"})

    def apply(self, step, dt=1):
        self.world = project_step(self.world, step, self.plan, self.layout, duration_s=dt)

    def test_full_matrix_nominal_ledger(self):
        self.assertEqual(len(self.plan["targets"]), 21)
        self.assertEqual(self.plan["requirements"]["tips"], 55)
        self.assertEqual(self.plan["requirements"]["stock_uL"], {"ZN-STOCK": 6600, "L-STOCK": 2475, "WATER": 12525})
        recipe = self.plan["targets"]["S08"]
        self.assertEqual(recipe["recipe_uL"], {"W80": 500, "L-STOCK": 375, "WATER": 125})
        for step in self.plan["steps"]:
            if step["kind"] in {"aspirate", "dispense"}:
                self.assertLessEqual(step["volume_uL"], 1000)
                self.assertGreaterEqual(step["volume_uL"], 25)
        while True:
            group, wake = ready_group(self.plan, self.world)
            if wake is not None:
                pass_time(self.world, wake)
            elif group is None:
                break
            else:
                for step in self.plan["steps"]:
                    if step["id"] in group["step_ids"]:
                        self.apply(step)
        report = verify_world(self.world, self.plan)
        self.assertTrue(report["passed"], report)
        self.assertEqual(total(self.world)["volume_uL"], 46000)
        self.assertEqual([self.world["vials"][f"V-{i}"]["liquid"]["volume_uL"] for i in
                          ("ZN-STOCK", "L-STOCK", "WATER", "W32", "S01", "C01")],
                         [9400, 9525, 5475, 1500, 900, 1000])

    def test_b2_candidates_clear_actual_storage_requirement(self):
        current = self.world["modules"]["M03"]["location"]["dock_id"]
        self.assertEqual(self.layout["docks"][current]["role"], "storage")
        first = next(geometry_candidates(self.layout, self.world, {"M01", "M03"}, 4))
        self.assertTrue(first.relocations)
        self.assertEqual(self.layout["docks"][first.dock_by_module["M03"]]["role"], "operation")
        self.assertEqual(self.world["modules"]["M03"]["location"]["dock_id"], current)

    def test_saturated_operation_zone_retries_using_empty_storage(self):
        self.world["modules"]["M03"]["location"]["dock_id"] = "D2"
        needed = {"M01", "M02", "M03", "M04"}
        offers = geometry_candidates(self.layout, self.world, needed, 4)
        self.assertEqual(next(offers).relocations, ())
        alternate = next(offers)
        self.assertGreaterEqual(len(alternate.relocations), 3)
        self.assertNotEqual(set(alternate.dock_by_module.items()), {(module, value["location"]["dock_id"])
                                                                  for module, value in self.world["modules"].items()})
        first_target = alternate.relocations[0][1]
        self.assertNotEqual(self.layout["docks"][first_target]["role"], "operation")

    def test_reject_wrong_cap_full_slots_missing_stock_and_open_transport(self):
        step, source_open, _, aspiration = self.plan["steps"][:4]
        vial = self.world["vials"][step["vial_id"]]
        cap = self.world["caps"][vial["cap_id"]]
        cap["vial_id"] = "V-W80"
        with self.assertRaisesRegex(Rejected, "wrong_cap_identity"):
            self.apply(step)
        cap["vial_id"] = vial["vial_id"]
        self.apply(step)
        self.assertFalse(cap_closed(self.world, "V-W32"))
        move = {"id": "blocked-move", "phase": "working_liquids", "kind": "relocate_module", "module_id": "M03", "dock_id": "D2"}
        with self.assertRaisesRegex(Rejected, "open_module_payload"):
            self.apply(move)
        self.layout["stations"]["cap_parking"]["slots"] = 1
        with self.assertRaisesRegex(Rejected, "cap_parking_full"):
            self.apply(source_open)
        self.layout["stations"]["cap_parking"]["slots"] = 6
        self.apply(source_open)
        self.apply(self.plan["steps"][2])
        self.world["vials"][aspiration["vial_id"]]["liquid"] = liquid()
        unchanged = deepcopy(self.world)
        with self.assertRaisesRegex(Rejected, "insufficient_liquid_above_dead_volume"):
            self.apply(aspiration)
        self.assertEqual(self.world, unchanged)

    def test_reject_zero_transfer_and_cap_slot_alias(self):
        for step in self.plan["steps"][:3]:
            self.apply(step)
        with self.assertRaisesRegex(Rejected, "bad_protocol_field"):
            self.apply({**self.plan["steps"][3], "volume_uL": 0})
        self.assertNotEqual(self.world["caps"]["CAP-W32"]["location"], self.world["caps"]["CAP-ZN-STOCK"]["location"])

    def test_clock_guard_and_fractional_transfer(self):
        with self.assertRaisesRegex(Rejected, "simulation_time_regression"):
            pass_time(self.world, -1)
        account = liquid(3, amounts={"zn": "1"}, sources={"WATER": "3"})
        self.assertEqual(Fraction(portion(account, 2)["amounts_nmol"]["zn"]), Fraction(2, 3))
        self.assertEqual(strokes(1020, 25, 1000), (510, 510))

    def test_protocol_rejects_off_grid_and_incomplete_variants(self):
        protocol = deepcopy(self.plan["protocol"])
        protocol["working_volume_uL"] = 3001
        with self.assertRaisesRegex(Rejected, "volume_off_integer_uL_grid"):
            compile_protocol(protocol)
        protocol["working_volume_uL"] = 3000
        protocol["sampling"]["all_samples"] = False
        with self.assertRaisesRegex(Rejected, "incomplete_standard_campaign"):
            compile_protocol(protocol)
