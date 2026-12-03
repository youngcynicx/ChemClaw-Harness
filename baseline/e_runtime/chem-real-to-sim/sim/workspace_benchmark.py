"""Held-out stratified benchmark with independent, simulator-checked reference outcomes."""

import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
from statistics import mean, median

import numpy as np

from replay import read_timeline
from scene import Workcell
from spatial_api import SpatialError
from workspace_agent import HarnessAgent
from workspace_compiler import METHODS, error_evidence
from workspace_domain import MODULES, MIX, STOCK, Obstacle, Protocol, Scenario, standard_protocol
from workspace_motion import Builder, Limits, SearchBudget, SearchLimit, compile_skill_chain, screen_endpoints
from workspace_scene import BlockedMotion, WorkspaceScene

HELDOUT_SEED = 20261202
STRATA = (("random_starts", 24), ("partial_occupancy", 20), ("obstacle_and_order", 12),
          ("isolated_reach_only", 16), ("stale_after_rebuild", 16), ("provably_infeasible", 20))
REFERENCE_LIMITS = Limits(layouts=48, samples=60000, astar_per_plane=95)
_CELL = None


@dataclass(frozen=True)
class Case:
    id: str
    seed: int
    stratum: str
    scenario: Scenario
    protocol: Protocol
    reference: str
    witness_moves: tuple = ()


def cell():
    global _CELL
    if _CELL is None:
        _CELL = Workcell(read_timeline())
    return _CELL


def sample_case(index, seed, stratum, ordinal):
    rng = np.random.default_rng(seed)
    name = f"test-{index:03d}"
    volumes = tuple(map(int, rng.integers(14700, 18500, size=2)))
    source = ("A", "B")[int(rng.integers(0, 2))]
    amount = int(rng.integers(60, 301))
    protocol = standard_protocol(stock=source, ul=amount)
    reference, witness = "feasible", ()
    fields = {"id": name, "stock_ul": volumes}
    if stratum in ("random_starts", "stale_after_rebuild"):
        options = (
            (("D0", "D2"), ()), (("D1", "D2"), ()),
            (("D0", "D4"), ((STOCK, "D2"),)), (("D1", "D4"), ((STOCK, "D2"),)),
            (("D3", "D4"), ((STOCK, "D2"), (MIX, "D1"))), (("D4", "D2"), ((MIX, "D1"),)),
        )
        start, witness = options[int(rng.integers(2 if stratum == "stale_after_rebuild" else 0, len(options)))]
        fields["start"] = start
    elif stratum == "partial_occupancy":
        occupied = ("D0", "D1")[int(rng.integers(0, 2))]
        extra = ((), ("D5",), ("D3",))[int(rng.integers(0, 3))]
        fields.update(start=("D4", "D2"), blocked=(occupied, *extra))
        witness = ((MIX, "D1" if occupied == "D0" else "D0"),)
    elif stratum == "obstacle_and_order":
        dx, dy, dz = rng.uniform(-.09, .09, size=3)
        fields.update(start=("D2", "D3"), blocked=("D1", "D5"),
                      obstacles=(Obstacle("stock_access_beam", (-29. + dx, -356. + dy), (12., 14., 28.), 178. + dz),))
        protocol = standard_protocol(stock="A", ul=amount)
        witness = ((MIX, "D0"), (STOCK, "D4"), (STOCK, "D2"))
    elif stratum == "isolated_reach_only":
        offset = float(rng.uniform(-.19, .19))
        fields.update(start=("D0", "D2"), blocked=("D1", "D3", "D5"),
                      obstacles=(Obstacle("jaw_gate", (-81. + offset, -222.), (4., 8., 5.), 42.),))
        reference = "mandatory_gripper_collision"
    else:
        fields["start"] = ("D0", "D2")
        subtype = ordinal % 5
        if subtype == 0:
            fields.update(start=("D0", "D4"), blocked=("D2", "D3"))
            reference = "no_compatible_stock_dock"
        elif subtype == 1:
            fields["stock_closed"] = (source == "A", source == "B")
            reference = "sealed_stock"
        elif subtype == 2:
            fields["stock_ul"] = (0, volumes[1]) if source == "A" else (volumes[0], 0)
            reference = "stock_depleted"
        elif subtype == 3:
            protocol = standard_protocol(stock=source, ul=TIP_TEST_OVERFLOW_UL + int(rng.integers(0, 40)))
            reference = "pipette_capacity"
        else:
            protocol = standard_protocol(stock=source, ul=amount, buffer="4")
            reference = "occupied_sample_pocket"
    return Case(name, seed, stratum, Scenario(**fields), protocol, reference, witness)


TIP_TEST_OVERFLOW_UL = 1001


def cases(seed=HELDOUT_SEED):
    children = np.random.SeedSequence(seed).spawn(sum(size for _, size in STRATA))
    result = []
    for stratum, size in STRATA:
        for ordinal in range(size):
            idx = len(result)
            child = int(children[idx].generate_state(1, dtype=np.uint64)[0])
            result.append(sample_case(idx + 1, child, stratum, ordinal))
    assert len({case.seed for case in result}) == len(result)
    return tuple(result)


def reference_outcome(case):
    """Witnesses fixed by the generator, independent of any compared policy output."""
    scene = WorkspaceScene(cell(), case.scenario)
    state = scene.initial_frame()
    scene.check(state)
    budget = SearchBudget(REFERENCE_LIMITS)
    if case.reference == "feasible":
        checks = []
        order_evidence = None
        for module, dock in case.witness_moves:
            if case.stratum == "obstacle_and_order" and order_evidence is None:
                order_evidence = {
                    "initial_stock_to_D2_blocked": not scene.spatial.can_install(state, STOCK, "D2"),
                    "D2_initial_holder": MODULES[state.seats.index("D2")],
                }
            route = Builder(scene, state, budget).relocate(module, dock)
            state = route.end
            checks.append({"module": module, "dock": dock, **route.summary(), "transits": route.transits})
            if order_evidence is not None and module == MIX:
                try:
                    screen_endpoints(scene, state, case.protocol, 0, budget)
                except BlockedMotion as error:
                    order_evidence["stock_at_D3_named_poses"] = error.evidence
                try:
                    direct = Builder(scene, state, SearchBudget(Limits())).relocate(STOCK, "D2")
                except (BlockedMotion, SearchLimit) as error:
                    order_evidence["skipping_buffer"] = error_evidence(error)
                else:
                    order_evidence["skipping_buffer"] = {"status": "checked_alternative",
                                                          "transits": direct.transits}
        final = compile_skill_chain(scene, state, case.protocol, 0, budget)
        return {"label": "feasible", "basis": "Predeclared ordered route checked in an independent MuJoCo scene",
                "moves": checks, "skill": final.summary(), "final_seats": final.end.seats,
                "order_evidence": order_evidence, "final_ledger": final.end.ledger.record()}

    evidence = {"label": "infeasible", "basis": case.reference}
    if case.reference == "mandatory_gripper_collision":
        # Only D0 is a task Dock for mixing and only D2 fits stock. All required
        # isolated poses pass, but the fixed jaw-closing sweep has a collision.
        task_seats = [tuple(dock.id for dock in case.scenario.docks
                            if dock.accepts(module) and not dock.buffer and dock.id not in case.scenario.blocked)
                      for module in MODULES]
        if task_seats != [("D0", "D2"), ("D2",)]:
            raise AssertionError(f"Unexpected fixture task seats: {task_seats}")
        screen_endpoints(scene, state, case.protocol, 0, budget)
        try:
            compile_skill_chain(scene, state, case.protocol, 0, budget)
        except BlockedMotion as error:
            if not any("jaw_gate" in name for name in error.evidence.get("pair", [])):
                raise
            return {**evidence, "only_joint_goal": state.seats, "isolated_endpoints_passed": True,
                    "mandatory_sweep_witness": error.evidence}
        raise AssertionError("Jaw gate did not block the mandatory sweep")
    if case.reference == "no_compatible_stock_dock":
        available = [dock.id for dock in case.scenario.docks
                     if dock.accepts(STOCK) and not dock.buffer and dock.id not in case.scenario.blocked]
        assert not available
        return {**evidence, "available_task_docks_for_stock": available}
    stock = case.protocol.steps[2].slot
    amount = case.protocol.steps[2].ul
    if case.reference == "sealed_stock":
        assert case.scenario.stock_closed[("A", "B").index(stock)]
    elif case.reference == "stock_depleted":
        assert case.scenario.stock_ul[("A", "B").index(stock)] < amount
    elif case.reference == "pipette_capacity":
        assert amount > 1000
    elif case.reference == "occupied_sample_pocket":
        assert state.sample_at(case.protocol.steps[1].slot)
    else:
        raise AssertionError(case.reference)
    return {**evidence, "initial_ledger": state.ledger.record(), "requested_stock": stock, "requested_ul": amount}


def evaluate_method(case, method):
    agent = HarnessAgent(case.scenario, cell=cell())
    initial = agent.observe_scene()
    parsed = agent.compile_protocol(case.protocol.as_dict())
    decision = agent.plan_workspace(parsed["protocol_id"], method)
    record = {"method": method, "decision": decision, "planning_non_mutating": agent.observe_scene() == initial}
    if not decision.get("plan_id"):
        return record
    run = agent.execute_simulated_plan(decision["plan_id"], recovery_attempts=0)
    # Event readbacks, checkpoint validations and every rejected collision are retained.
    final = agent.observe_scene()
    validation = agent.validate_plan(decision["plan_id"])
    record.update(execution=run, verification=agent.verify_result(run["run_id"]),
                  old_plan_after_execution=validation, old_plan_guard_non_mutating=agent.observe_scene() == final)
    return record


def evaluate(case):
    reference = reference_outcome(case)
    return {"id": case.id, "seed": case.seed, "stratum": case.stratum, "scenario": case.scenario.as_dict(),
            "protocol": case.protocol.as_dict(), "reference": reference,
            "methods": {method: evaluate_method(case, method) for method in METHODS}}


def measure(records, method):
    method_rows = [row["methods"][method] for row in records]
    labels = [row["reference"]["label"] for row in records]
    planned = [row["decision"]["status"] for row in method_rows]
    successes = [row["execution"]["evidence"]["execution_metrics"] for row in method_rows
                 if row.get("execution", {}).get("status") == "completed"]
    reached = [row for row in method_rows if row.get("execution", {}).get("evidence", {})
               .get("execution_metrics", {}).get("layout_reached")]
    negative = labels.count("infeasible")
    positive = labels.count("feasible")
    correct_negative = sum(label == "infeasible" and plan == "infeasible" for label, plan in zip(labels, planned))
    correct_positive = sum(label == "feasible" and plan == "feasible" for label, plan in zip(labels, planned))
    times = [row["decision"]["evidence"]["planning_ms"] for row in method_rows]
    motion = [row["execution"]["evidence"]["execution_metrics"] for row in reached]
    return {
        "n": len(records), "layout_planned": planned.count("feasible"), "layout_reached": len(reached),
        "skills_completed": len(successes), "skills_failed_after_layout": len(reached) - len(successes),
        "declared_infeasible": planned.count("infeasible"), "budget_exhausted": planned.count("budget_exhausted"),
        "positive_reference": positive, "negative_reference": negative,
        "correct_negative_rejections": correct_negative, "correct_positive_accepts": correct_positive,
        "false_accepts": sum(l == "infeasible" and p == "feasible" for l, p in zip(labels, planned)),
        "false_rejections": sum(l == "feasible" and p == "infeasible" for l, p in zip(labels, planned)),
        "planning_classification_accuracy": (correct_negative + correct_positive) / len(records),
        "rejection_recall": correct_negative / negative if negative else None,
        "layout_reached_rate": len(reached) / len(records),
        "completion_rate": len(successes) / len(records),
        "completion_given_layout": len(successes) / len(reached) if reached else None,
        "planning_median_ms": median(times), "planning_p95_ms": float(np.quantile(times, .95)),
        "mean_completed_path_mm": mean(m["path_mm"] for m in successes) if successes else None,
        "mean_completed_relocations": mean(m["relocations"] for m in successes) if successes else None,
        "mean_reached_path_mm": mean(m["path_mm"] for m in motion) if motion else None,
        "mean_reached_relocations": mean(m["relocations"] for m in motion) if motion else None,
    }


def plain_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2) + "\n", encoding="utf-8")


def as_line(data):
    return json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def witnesses(value):
    if isinstance(value, dict):
        if value.get("kind") == "collision" and "pair" in value:
            yield value
        for child in value.values():
            yield from witnesses(child)
    elif isinstance(value, (tuple, list)):
        for child in value:
            yield from witnesses(child)


def finish(records, out, seed, workers):
    assert len(records) == sum(count for _, count in STRATA)
    assert all(row["planning_non_mutating"] and row.get("old_plan_guard_non_mutating", True)
               for record in records for row in record["methods"].values())
    stale = [record["methods"]["joint"] for record in records if record["stratum"] == "stale_after_rebuild"]
    checks = [row["execution"]["evidence"]["checkpoints"][0]["previous_plan_validation"]
              for row in stale if row.get("execution", {}).get("status") == "completed"]
    summary = {"schema_version": 1, "master_seed": seed, "total": len(records), "methods_per_case": len(METHODS),
               "worker_count": workers, "reference_method": "scripted motion witnesses and independent constraints",
               "limits": Limits().__dict__, "strata": dict(STRATA),
               "methods": {method: measure(records, method) for method in METHODS},
               "by_stratum": {name: {method: measure([r for r in records if r["stratum"] == name], method)
                                     for method in METHODS} for name, _ in STRATA},
               "stale_checks_after_layout": {"verified_stale": checks.count("stale_plan"), "eligible_cases": len(stale)}}
    plain_json(out / "summary.json", summary)
    with (out / "records.jsonl").open("w", encoding="utf-8") as raw, \
            (out / "failures.jsonl").open("w", encoding="utf-8") as failed:
        for record in records:
            raw.write(as_line(record) + "\n")
            for method, row in record["methods"].items():
                decision = row["decision"]["status"]
                outcome = row.get("execution", {}).get("status")
                collisions = list(witnesses(row))
                if decision != "feasible" or outcome != "completed" or collisions:
                    failed.write(as_line({"case_id": record["id"], "stratum": record["stratum"], "method": method,
                                          "reference": record["reference"]["label"], "decision": decision,
                                          "execution": outcome, "collision_witnesses": collisions,
                                          "full_record": f"records.jsonl#{record['id']}"}) + "\n")
    return summary


def source_digest():
    root = Path(__file__).parent
    digest = sha256()
    for path in sorted((*root.glob("*.py"), root / "standard_dock.json")):
        digest.update(path.name.encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=HELDOUT_SEED)
    parser.add_argument("--workers", type=int, default=min(6, os.cpu_count() or 1))
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.workers < 1:
        parser.error("--workers must be positive")
    args.out.mkdir(parents=True, exist_ok=True)
    checkpoints = args.out / ".checkpoints"
    checkpoints.mkdir(exist_ok=True)
    records, pending = {}, []
    test_cases = cases(args.seed)
    code = source_digest()
    for case in test_cases:
        key = sha256(as_line([code, args.workers, case.seed, case.scenario.as_dict(),
                              case.protocol.as_dict(), case.reference]).encode())
        path = checkpoints / f"{case.id}-{key.hexdigest()[:12]}.json"
        if path.exists():
            records[case.id] = json.loads(path.read_text(encoding="utf-8"))
        else:
            pending.append((case, path))
    if pending:
        with ProcessPoolExecutor(args.workers) as pool:
            jobs = {pool.submit(evaluate, case): (case, path) for case, path in pending}
            for job in as_completed(jobs):
                case, path = jobs[job]
                record = job.result()
                temp = path.with_suffix(".tmp")
                plain_json(temp, record)
                temp.replace(path)
                records[case.id] = record
                outcomes = " ".join(f"{method}={row.get('execution', row['decision'])['status']}"
                                    for method, row in record["methods"].items())
                print(f"{len(records):3d}/{len(test_cases)} {case.id} {case.stratum} {outcomes}", flush=True)
    report = finish([records[key] for key in sorted(records)], args.out, args.seed, args.workers)
    print(json.dumps(report["methods"], indent=2), flush=True)


if __name__ == "__main__":
    main()
