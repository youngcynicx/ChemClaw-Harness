"""Regression coverage for the v0.2-C/D simulator's public entry points."""

from dataclasses import replace
import unittest

from replay import read_timeline
from scene import Workcell
from spatial_api import SpatialError
from workspace_agent import HarnessAgent
from workspace_benchmark import HELDOUT_SEED, cases, reference_outcome
from workspace_domain import DEFAULT_DOCKS, MIX, STOCK, Obstacle, Scenario, standard_protocol
from workspace_motion import Limits, SearchBudget, compile_skill_chain, screen_endpoints
from workspace_scene import BlockedMotion


class WorkspaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cell = Workcell(read_timeline())

    def agent(self, scenario=Scenario(start=("D0", "D2"))):
        return HarnessAgent(scenario, cell=self.cell)

    def prepare(self, agent, protocol=None, **kwargs):
        parsed = agent.compile_protocol((protocol or standard_protocol()).as_dict())
        self.assertEqual(parsed["status"], "compiled")
        return agent.plan_workspace(parsed["protocol_id"], **kwargs)

    def test_dock_envelopes_and_keyed_mount(self):
        agent = self.agent()
        catalog = agent.query_modules()["evidence"]
        self.assertEqual(len(catalog["docks"]), 6)
        self.assertEqual(catalog["modules"][STOCK]["compatible_docks"], ["D2", "D3", "D4"])
        self.assertEqual(catalog["modules"][MIX]["grasp_tcp_local_m"], (.11, 0., .046))
        self.assertTrue(DEFAULT_DOCKS[4].buffer)
        self.assertFalse(DEFAULT_DOCKS[0].accepts(MIX, 180))
        self.assertTrue(DEFAULT_DOCKS[0].accepts(MIX, 360))
        with self.assertRaises(SpatialError):
            agent.scene.spatial.support(agent.frame, STOCK, "D1")
        with self.assertRaises(SpatialError):
            agent.scene.spatial.support(agent.frame, STOCK, "D0")

    def test_arbitrary_candidate_parameters_use_local_targets(self):
        docks = (*DEFAULT_DOCKS[:1], replace(DEFAULT_DOCKS[1], xy_mm=(158, -109)), *DEFAULT_DOCKS[2:])
        first = self.agent(Scenario(start=("D1", "D2")))
        second = self.agent(Scenario(start=("D1", "D2"), docks=docks))
        one = first.scene.spatial.target(first.frame, MIX, "dispense:0")
        two = second.scene.spatial.target(second.frame, MIX, "dispense:0")
        self.assertAlmostEqual(two.target.xyz[0] - one.target.xyz[0], .008)
        self.assertAlmostEqual(two.target.xyz[1] - one.target.xyz[1], .005)
        self.assertAlmostEqual(one.target.xyz[2], two.target.xyz[2])

    def test_protocol_contract_exposes_required_tools_and_rejects_invalid_types(self):
        agent = self.agent()
        base = standard_protocol().as_dict()
        parsed = agent.compile_protocol(base)
        self.assertEqual(parsed["evidence"]["tools"], ["gripper", "pipette"])
        self.assertEqual(parsed["evidence"]["ordered_operations"],
                         ["pick:2", "place:0", "aspirate:A", "dispense:0", "pick:0", "place:1"])
        base["steps"][2]["ul"] = True
        self.assertEqual(agent.compile_protocol(base)["status"], "invalid_input")
        self.assertEqual(agent.validate_plan("foreign")["status"], "invalid_input")

    def test_two_carriers_complete_and_old_plan_is_rejected_at_rebuild(self):
        agent = self.agent(Scenario())
        before = agent.observe_scene()
        decision = self.prepare(agent)
        self.assertEqual(decision["status"], "feasible")
        self.assertEqual(agent.observe_scene(), before)
        self.assertEqual(agent.validate_plan(decision["plan_id"])["status"], "valid")
        returned = agent.execute_simulated_plan(decision["plan_id"], capture_trace=True)
        self.assertEqual(returned["status"], "completed")
        self.assertEqual(agent.verify_result(returned["run_id"])["status"], "verified_sim")
        log = returned["evidence"]
        seats = [event for event in log["events"] if event["event"] == "module_seated"]
        self.assertEqual({event["object"] for event in seats}, {MIX, STOCK})
        self.assertEqual(log["checkpoints"][0]["previous_plan_validation"], "stale_plan")
        self.assertLessEqual(log["execution_metrics"]["max_measured_tcp_step_mm"], 5.01)
        self.assertLessEqual(log["execution_metrics"]["max_joint_step_deg"], 12)
        self.assertEqual(log["start"]["ledger"]["tip_ul"], 0)
        self.assertEqual(log["end"]["ledger"]["tip_ul"], 0)
        self.assertEqual(log["end"]["ledger"]["stock_ul"]["A"], 16080)
        self.assertEqual(log["end"]["ledger"]["sample_ul"]["sample-2"], 120)
        snapshot = agent.observe_scene()
        self.assertEqual(agent.execute_simulated_plan(decision["plan_id"])["status"], "stale_plan")
        self.assertEqual(agent.observe_scene(), snapshot)

    def test_multiple_stock_aspirations_same_ledger(self):
        agent = self.agent()
        spec = standard_protocol(stock="A", ul=100).as_dict()
        spec["steps"][2]["ul"] = 40
        spec["steps"].insert(3, {"action": "aspirate", "module": STOCK, "slot": "B", "ul": 60})
        parsed = agent.compile_protocol(spec)
        decision = agent.plan_workspace(parsed["protocol_id"])
        outcome = agent.execute_simulated_plan(decision["plan_id"])["evidence"]
        events = [event for event in outcome["events"] if event["event"] in ("aspirate", "dispense")]
        self.assertEqual([(event["ul"], event["ledger_after"]["tip_ul"]) for event in events],
                         [(40, 40), (60, 100), (100, 0)])
        self.assertTrue(outcome["liquid_conserved"])
        self.assertEqual(outcome["verification"]["ledger"]["stock_ul"], {"A": 16160, "B": 15240})

    def test_capped_or_exhausted_stock_and_invalid_pocket_are_nonmutating(self):
        cases = ((Scenario(start=("D0", "D2"), stock_closed=(True, False)), standard_protocol()),
                 (Scenario(start=("D0", "D2"), stock_ul=(0, 15000)), standard_protocol()),
                 (Scenario(start=("D0", "D2")), standard_protocol(ul=1001)),
                 (Scenario(start=("D0", "D2")), standard_protocol(buffer="4")))
        for scenario, protocol in cases:
            with self.subTest(scenario=scenario, protocol=protocol):
                agent = self.agent(scenario)
                before = agent.observe_scene()
                decision = self.prepare(agent, protocol)
                self.assertEqual(decision["status"], "infeasible")
                self.assertTrue(decision["evidence"]["search_complete"])
                self.assertEqual(agent.observe_scene(), before)

    def test_budget_exhausted_is_not_a_proof(self):
        agent = self.agent()
        before = agent.observe_scene()
        for limits in (Limits(layouts=0), Limits(samples=1)):
            result = self.prepare(agent, limits=limits)
            self.assertEqual(result["status"], "budget_exhausted")
            self.assertFalse(result["evidence"]["search_complete"])
            self.assertFalse(result.get("plan_id"))
            self.assertTrue(result["evidence"]["budget_witnesses"])
            self.assertEqual(agent.observe_scene(), before)

    def test_goal_poses_reachable_but_gripper_sweep_collides(self):
        scenario = Scenario(start=("D0", "D2"), blocked=("D1", "D3", "D5"),
                            obstacles=(Obstacle("jaw_gate", (-81, -222), (4, 8, 5), 42),))
        agent = self.agent(scenario)
        protocol = standard_protocol()
        screen_endpoints(agent.scene, agent.frame, protocol, 0, SearchBudget(Limits()))
        with self.assertRaises(BlockedMotion) as problem:
            compile_skill_chain(agent.scene, agent.frame, protocol, 0, SearchBudget(Limits()))
        self.assertIn("obstacle_jaw_gate", problem.exception.evidence["pair"])
        self.assertLess(problem.exception.evidence["signed_distance_mm"], -.1)
        geom = self.prepare(agent, method="geometry")
        joint = self.prepare(agent)
        self.assertEqual((geom["status"], joint["status"]), ("feasible", "infeasible"))
        before = agent.observe_scene()
        outcome = agent.execute_simulated_plan(geom["plan_id"])
        self.assertEqual(outcome["status"], "skill_preflight_failed")
        self.assertEqual(agent.observe_scene(), before)

    def test_buffer_and_order_are_verified_against_an_obstacle(self):
        case = next(case for case in cases() if case.stratum == "obstacle_and_order")
        proof = reference_outcome(case)
        self.assertEqual(proof["label"], "feasible")
        self.assertEqual([check["dock"] for check in proof["moves"]], ["D0", "D4", "D2"])
        self.assertTrue(proof["order_evidence"]["initial_stock_to_D2_blocked"])
        evidence = proof["order_evidence"]["stock_at_D3_named_poses"]["witness"]
        self.assertIn("obstacle_stock_access_beam", evidence["pair"])

    def test_recovery_keeps_the_actual_tip_and_does_not_reaspirate(self):
        agent = self.agent()
        decision = self.prepare(agent)
        plan = agent.plans[decision["plan_id"]]
        stop = next(i for i, sample in enumerate(plan.forecast.samples) if sample.mark and sample.mark.event == "aspirate")
        run = agent.execute_simulated_plan(decision["plan_id"], interrupt_after_samples=stop)
        self.assertEqual(run["status"], "completed")
        evidence = run["evidence"]
        failure = evidence["recovery"][0]
        self.assertEqual(failure["actual"]["ledger"]["tip_ul"], 120)
        self.assertEqual(failure["actual"]["ledger"]["stock_ul"]["A"], 16080)
        self.assertEqual(failure["actual"]["cursor"], 3)
        self.assertEqual(failure["replan"]["status"], "feasible")
        self.assertEqual(sum(event["event"] == "aspirate" for event in evidence["events"]), 1)
        self.assertTrue(evidence["liquid_conserved"])

    def test_recovery_keeps_a_held_module_and_its_readback(self):
        agent = self.agent(Scenario(start=("D0", "D4")))
        decision = self.prepare(agent)
        route = agent.plans[decision["plan_id"]].moves[0]
        stop = next(i for i, sample in enumerate(route.samples) if sample.mark and sample.mark.event == "module_attached")
        run = agent.execute_simulated_plan(decision["plan_id"], interrupt_after_samples=stop + 7)
        self.assertEqual(run["status"], "completed")
        evidence = run["evidence"]
        partial = evidence["recovery"][0]["actual"]
        self.assertEqual(partial["held"], STOCK)
        self.assertEqual(partial["modules"][STOCK]["support"], "held")
        self.assertIsNone(partial["modules"][STOCK]["dock"])
        self.assertNotEqual(partial["modules"][STOCK]["pose"], evidence["start"]["modules"][STOCK]["pose"])
        self.assertEqual(evidence["recovery"][0]["replan"]["status"], "feasible")
        self.assertEqual(evidence["end"]["modules"][STOCK]["dock"], "D2")

    def test_stop_without_automatic_recovery_can_resume_from_a_held_vial(self):
        agent = self.agent()
        decision = self.prepare(agent)
        plan = agent.plans[decision["plan_id"]]
        idx = next(i for i, sample in enumerate(plan.forecast.samples) if sample.mark and sample.mark.event == "vial_attached")
        partial = agent.execute_simulated_plan(decision["plan_id"], interrupt_after_samples=idx, recovery_attempts=0)
        self.assertEqual(partial["status"], "interrupted")
        self.assertEqual(partial["evidence"]["end"]["held"], "sample-2")
        self.assertEqual(partial["evidence"]["end"]["cursor"], 1)
        self.assertEqual(agent.verify_result(partial["run_id"])["status"], "unverified")
        recompiled = agent.plan_workspace(plan.protocol.id)
        self.assertEqual(recompiled["status"], "feasible")
        result = agent.execute_simulated_plan(recompiled["plan_id"])
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["evidence"]["verification"]["sample_slots"]["sample-2"], "1")

    def test_dataset_seed_distinct_and_reproducible(self):
        first, repeat = cases(HELDOUT_SEED), cases(HELDOUT_SEED)
        self.assertEqual(first, repeat)
        self.assertEqual(len(first), 108)
        self.assertEqual(len({case.seed for case in first}), 108)
        self.assertNotEqual(first[0].seed, cases(HELDOUT_SEED + 1)[0].seed)


if __name__ == "__main__":
    unittest.main()
