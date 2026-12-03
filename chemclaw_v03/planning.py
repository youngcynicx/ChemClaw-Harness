"""Dependency and aging scheduling, and B2 planning of full physical skill chains."""

from collections import deque
from dataclasses import dataclass, replace

from .protocol import Rejected
from .world import project_step


@dataclass(frozen=True)
class Candidate:
    relocations: tuple
    dock_by_module: dict


@dataclass(frozen=True)
class Prepared:
    step: dict
    expected_revision: int
    motion: object


def ready_group(plan, world):
    """Return the next group or earliest permitted wake-up, keeping a partial group intact."""
    completed = set(world["done"])
    active, ready, wake = [], [], []
    for group in plan["groups"]:
        work = set(group["step_ids"])
        if work <= completed or not set(group["requires"]) <= completed:
            continue
        if work & completed:
            active.append(group)
        elif group["phase"] in {"characterization", "archive"}:
            timing = world["samples"][group["sample_id"]]
            ready_at = timing["ready_at_s"]
            if ready_at is None:
                raise Rejected("reaction_time_not_recorded", sample_id=group["sample_id"])
            if ready_at > world["sim_time_s"]:
                wake.append(ready_at)
            else:
                ready.append((timing["deadline_s"], group["id"], group))
        else:
            ready.append((float("inf"), group["id"], group))
    if len(active) > 1:
        raise Rejected("multiple_partial_groups_require_reconciliation")
    if active:
        return active[0], None
    if ready:
        return min(ready)[2], None
    return None, min(wake, default=None)


def required_modules(world, group_steps):
    module_ids = set()
    for step in group_steps:
        if step["kind"] == "archive" or "vial_id" not in step:
            continue
        vial = world["vials"][step["vial_id"]]
        location = vial["location"]
        if vial["position_evidence"] == "unknown" or location["kind"] != "slot":
            raise Rejected("unable_to_resolve_required_vial", vial_id=step["vial_id"], location=location)
        module_ids.add(location["module_id"])
    return module_ids


def geometry_candidates(layout, before, needed, max_relocations):
    """Enumerate feasible geometric placements of the complete required module set."""
    usable = set(layout["docks"]) - set(layout.get("unavailable_docks", ()))
    operating = {dock_id for dock_id in usable if layout["docks"][dock_id]["role"] in {"operation", "operational"}}
    current = {}
    for module_id, module in before["modules"].items():
        where = module["location"]
        if where["kind"] != "dock" or module["position_evidence"] == "unknown":
            raise Rejected("module_position_requires_verification", module_id=module_id)
        current[module_id] = where["dock_id"]
    if len(needed) > len(operating) or not usable - set(current.values()):
        raise Rejected("insufficient_operational_docks_or_buffer", required=len(needed), operating=len(operating))

    order = sorted(current)
    queue = deque([(current, ())])
    seen = {tuple(current[module] for module in order)}
    while queue:
        placement, moves = queue.popleft()
        still_missing = needed - {module for module, dock_id in placement.items() if dock_id in operating}
        if not still_missing:
            yield Candidate(moves, placement)
        if len(moves) >= max_relocations:
            continue

        free = usable - set(placement.values())
        choices = []
        for module in order:
            source = placement[module]
            if module in needed:
                targets = free & operating
                if not targets and not still_missing:
                    # A saturated operation zone can still be permuted via a real spare dock.
                    targets = free - operating
            elif still_missing and source in operating:
                targets = free - operating
            elif not still_missing and source in operating:
                targets = free - operating if free - operating else free
            else:
                continue
            start = layout["docks"][source]["xy_mm"]
            for target in targets:
                end = layout["docks"][target]["xy_mm"]
                distance = sum((a - b) ** 2 for a, b in zip(start, end))
                choices.append((module not in still_missing, distance, module, target))
        for _, _, module, target in sorted(choices):
            alternative = {**placement, module: target}
            fingerprint = tuple(alternative[found] for found in order)
            if fingerprint not in seen:
                seen.add(fingerprint)
                queue.append((alternative, moves + ((module, target),)))


def plan_group(before, group, plan, layout, backend, motion_rejected, *, audits, progress=None, check_control=None):
    step_ids = set(group["step_ids"]) - set(before["done"])
    steps = [step for step in plan["steps"] if step["id"] in step_ids]
    needed = required_modules(before, steps)
    limits = plan["devices"]["planning"]
    candidates = geometry_candidates(layout, before, needed, limits["max_relocations"])
    attempted, preflights, dense_checks, failures = 0, 0, 0, []
    for candidate in candidates:
        if attempted >= limits["max_layout_candidates"]:
            raise Rejected("budget_exhausted", method="B2", preflights=preflights, candidates=attempted, failures=failures)
        attempted += 1
        prepared, preview = [], before
        moves = [{"id": f"{group['id']}-layout-r{before['world_revision']}-{i + 1}", "group_id": group["id"],
                  "kind": "relocate_module", "module_id": module_id, "dock_id": dock_id,
                  "phase": group["phase"], "depends_on": []} for i, (module_id, dock_id) in enumerate(candidate.relocations)]
        try:
            for step in moves + steps:
                if check_control:
                    check_control()
                motion = None
                after = project_step(preview, step, plan, layout)
                if step["kind"] != "archive":
                    if preflights >= limits["max_preflights_per_group"]:
                        raise Rejected("budget_exhausted", method="B2", preflights=preflights, candidates=attempted)
                    preflights += 1
                    motion = backend.generate(step, preview, after)
                    after = project_step(preview, step, plan, layout, duration_s=motion.frames[-1]["t_s"])
                    after["motion_checkpoint"] = backend.checkpoint(motion)
                prepared.append(Prepared(step, preview["world_revision"], motion))
                preview = after
            checked = sum(item.motion is not None for item in prepared)
            dense_checks += checked
            if progress:
                progress("generated", {"candidate": attempted, "layout": candidate.dock_by_module,
                                       "motion_steps": checked, "group_id": group["id"]})
            for index, validated in audits.inspect(prepared, motion_rejected, check_control=check_control):
                step = prepared[index].step
                prepared[index] = replace(prepared[index], motion=validated)
                if progress:
                    progress("skill_validated", {"candidate": attempted, "step_id": step["id"], "group_id": group["id"],
                                                "completed_index": index + 1, "total_steps": len(prepared)})
        except (Rejected, motion_rejected) as error:
            if error.reason in {"budget_exhausted", "control_pending"}:
                raise
            if error.details.get("step_id"):
                step = next((item for item in moves + steps if item["id"] == error.details["step_id"]), step)
            record = {"candidate": attempted, "step_id": step["id"], "kind": step["kind"],
                      "vial_id": step.get("vial_id"), "module_id": step.get("module_id"),
                      "dock_id": step.get("dock_id"), "layout": candidate.dock_by_module, "relocations": candidate.relocations,
                      "reason": error.reason, "details": error.details, "preflights": preflights, "dense_checks": dense_checks}
            failures.append(record)
            if progress:
                progress("rejected", record)
            continue
        decision = {"method": "B2", "result": "feasible", "group": group["id"], "candidates": attempted,
                    "preflights": preflights, "dense_checks": dense_checks,
                    "layout": candidate.dock_by_module, "relocations": candidate.relocations,
                    "decision": "relocate" if moves else "reuse_layout", "world_revision": before["world_revision"],
                    "world_id": before["run_id"], "dependency_versions": {module: value["version"]
                                                                           for module, value in before["modules"].items()}}
        return prepared, decision
    reason = "no_complete_skill_chain_within_candidate_model" if attempted else "no_geometric_layout_within_move_budget"
    raise Rejected(reason, method="B2", result="unknown", preflights=preflights, candidates=attempted, failures=failures)
