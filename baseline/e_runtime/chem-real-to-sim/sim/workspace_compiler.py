"""Deterministic graph search over keyed Dock assignments and checked motion edges."""

from dataclasses import dataclass, replace
from heapq import heappop, heappush
from itertools import count, product
from time import perf_counter

import numpy as np

from harness_standard import GRASP_TCP
from rebuild_motion import distance
from rebuild_scene import OPEN_JAW
from spatial_api import PlanStamp, SpatialError
from workspace_domain import FIXED_LAYOUT, MODULES, Frame, Protocol, updated, transition
from workspace_motion import (Builder, Limits, Route, SearchBudget, SearchLimit, compile_skill_chain,
                              screen_endpoints)
from workspace_scene import BlockedMotion

METHODS = ("fixed", "geometry", "joint")
MOVE_COST_MM = 220.
PROOF_SCOPE = "declared Docks, keyed 0° installation, fixed vertical FR3 branches and discrete transit catalog"


def error_evidence(error):
    return getattr(error, "evidence", {"reason": str(error), "kind": "state_constraint"})


def route_cost(route):
    metrics = route.summary()
    clearance = max(0., min(25., metrics["mean_clearance_mm_capped"]))
    joint_margin = max(0., min(60., metrics["min_joint_margin_deg"]))
    return (metrics["path_mm"] + MOVE_COST_MM * metrics["relocations"]
            + (25. - clearance) + .55 * (60. - joint_margin))


@dataclass(frozen=True)
class Plan:
    stamp: PlanStamp
    protocol: Protocol
    cursor: int
    method: str
    moves: tuple[Route, ...]
    target_seats: tuple[str, str]
    forecast: Route | None
    score_mm: float

    def record(self):
        return {
            "revision": self.stamp.revision, "protocol_id": self.protocol.id, "cursor": self.cursor,
            "method": self.method, "target_layout": dict(zip(MODULES, self.target_seats, strict=True)),
            "weighted_cost_mm": self.score_mm,
            "reconstruction": [{**route.summary(),
                                "module": next(sample.mark.object for sample in route.samples
                                               if sample.mark and sample.mark.event == "module_seated"),
                                "final_seats": route.end.seats,
                                "transits": route.transits} for route in self.moves],
            "skill_chain_forecast": None if self.forecast is None else {
                **self.forecast.summary(), "targets": self.forecast.targets, "transits": self.forecast.transits,
            },
        }


@dataclass(frozen=True)
class Decision:
    status: str
    plan: Plan | None
    evidence: dict

    def record(self):
        return {"status": self.status, "plan": self.plan.record() if self.plan else None, "evidence": self.evidence}


@dataclass(frozen=True)
class Label:
    key: tuple
    frame: Frame
    moves: tuple[Route, ...]
    cost: float


@dataclass(frozen=True)
class Edge:
    parent: Label
    module: str
    dock: str
    seats: tuple


def inventory_feasible(scene, frame, protocol, cursor):
    if frame.held in MODULES:
        frame = replace(frame, held=None)
    for step in protocol.steps[cursor:]:
        frame = transition(frame, step, scene.scenario)
    if frame.held is not None:
        raise SpatialError("The complete protocol must finish with the sample supported")
    return frame


def projected_frame(scene, frame, seats):
    held = frame.held if frame.held not in MODULES else None
    return replace(frame, left=scene.homes["L"], right=scene.homes["R"], seats=seats,
                   positions=tuple(scene.spatial.seats[name] for name in seats),
                   held=held, jaw=frame.jaw if held else OPEN_JAW, grip=held, tip=None)


def path_floor(scene, projection, protocol, cursor):
    """Euclidean lower bound across required poses; reject unreachable named poses."""
    last = {side: np.asarray(projection.tcp(side)) for side in ("L", "R")}
    cost = 0.
    for index, step in enumerate(protocol.steps[cursor:], cursor):
        target = scene.spatial.target(projection, step.module, step.operation)
        side = target.side
        points = [getattr(target, part).xyz for part in ("approach", "target", "retreat")]
        try:
            for point in points:
                scene.solve(side, point)
        except BlockedMotion as error:
            raise BlockedMotion(f"{step.operation} requires an unreachable waypoint", kind="endpoint_ik",
                                step=index, witness=error.evidence) from error
        if step.action != "pick":
            points.append(scene.homes[side])
        for point in points:
            point = np.asarray(point)
            cost += distance(last[side], point) * 1000
            last[side] = point
    return cost


def move_floor(scene, frame, module, destination):
    idx = MODULES.index(module)
    dest = np.add(scene.spatial.seats[destination], GRASP_TCP)
    home = np.asarray(scene.homes["R"])
    if frame.held == module:
        source = np.asarray(frame.right)
        path = distance(source, dest) + distance(dest, home)
    else:
        source = np.add(frame.positions[idx], GRASP_TCP)
        path = distance(np.asarray(frame.right), source) + distance(source, dest) + distance(dest, home)
    return path * 1000 + MOVE_COST_MM


def search(scene, start, stamp, protocol, cursor=0, method="joint", limits=Limits()):
    if method not in METHODS:
        raise ValueError(f"Unknown planning method {method}")
    return WorkspaceSearch(scene, start, stamp, protocol, cursor, method, limits).run()


class WorkspaceSearch:
    def __init__(self, scene, start, stamp, protocol, cursor, method, limits):
        self.scene, self.start, self.stamp = scene, start, stamp
        self.protocol, self.cursor, self.method = protocol, cursor, method
        self.budget = SearchBudget(limits)
        self.started = perf_counter()
        self.incomplete = []
        self.audit = {"goal_checks": [], "move_checks": [], "inventory": None, "selection": None,
                      "scope": PROOF_SCOPE, "start_seats": start.seats}
        self.goals = {}

    def set_goals(self):
        docks = self.scene.spatial.docks
        options = [[name for name, dock in docks.items()
                    if not dock.buffer and name not in self.scene.scenario.blocked and dock.accepts(module)]
                   for module in MODULES]
        for seats in product(*options):
            if seats[0] == seats[1] or (self.method == "fixed" and seats != FIXED_LAYOUT):
                continue
            if self.start.held is not None and self.start.held not in MODULES and seats != self.start.seats:
                continue
            if self.cursor == len(self.protocol.steps) and all(self.start.seats) and seats != self.start.seats:
                continue
            try:
                projection = projected_frame(self.scene, self.start, seats)
                bound = path_floor(self.scene, projection, self.protocol, self.cursor)
            except (BlockedMotion, SpatialError) as error:
                self.audit["goal_checks"].append({"seats": seats, "status": "reject", **error_evidence(error)})
            else:
                self.goals[seats] = bound if self.method == "joint" else 0.

    def heuristic(self, frame):
        # Only the carrier displacement is charged here. Actual edges include the
        # approach and retreat, so this remains a lower bound through buffers.
        result = float("inf")
        for seats, skill in self.goals.items():
            cost = skill
            for module, seat, destination in zip(MODULES, frame.seats, seats, strict=True):
                if seat != destination:
                    initial = (np.subtract(frame.right, GRASP_TCP) if frame.held == module
                               else frame.positions[MODULES.index(module)])
                    length = distance(np.asarray(initial), np.asarray(self.scene.spatial.seats[destination]))
                    cost += length * 1000 + MOVE_COST_MM
            result = min(result, cost)
        return result

    def check_goal(self, label):
        if label.frame.seats not in self.goals:
            return None
        seats = label.frame.seats
        try:
            screen_endpoints(self.scene, label.frame, self.protocol, self.cursor, self.budget)
            forecast = (compile_skill_chain(self.scene, label.frame, self.protocol, self.cursor, self.budget)
                        if self.method == "joint" else None)
        except (BlockedMotion, SpatialError, SearchLimit) as error:
            self.audit["goal_checks"].append({"seats": seats, "status": "budget_exhausted" if isinstance(error, SearchLimit)
                                             else "reject", **error_evidence(error)})
            if isinstance(error, SearchLimit):
                self.incomplete.append(error.evidence)
            return None
        cost = label.cost + (route_cost(forecast) if forecast else 0.)
        self.audit["goal_checks"].append({"seats": seats, "status": "feasible", "isolated_endpoints": True,
                                         "full_chain": forecast is not None, "weighted_cost_mm": cost})
        return Plan(self.stamp, self.protocol, self.cursor, self.method, label.moves, seats, forecast, cost)

    def outgoing(self, label):
        frame = label.frame
        for index, module in enumerate(MODULES):
            if frame.held is not None and frame.held != module:
                continue
            for dock in self.scene.spatial.docks:
                if self.scene.spatial.can_install(frame, module, dock):
                    yield Edge(label, module, dock, updated(frame.seats, index, dock))

    def check_move(self, edge):
        event = {"from": edge.parent.frame.seats, "to": edge.seats, "module": edge.module, "dock": edge.dock}
        try:
            route = Builder(self.scene, edge.parent.frame, self.budget).relocate(edge.module, edge.dock)
        except (BlockedMotion, SpatialError, SearchLimit) as error:
            status = "budget_exhausted" if isinstance(error, SearchLimit) else "reject"
            self.audit["move_checks"].append({**event, "status": status, **error_evidence(error)})
            if isinstance(error, SearchLimit):
                self.incomplete.append(error.evidence)
            return None
        metrics = route.summary()
        self.audit["move_checks"].append({**event, "status": "feasible", "path_mm": metrics["path_mm"],
                                          "clearance_mm": metrics["min_clearance_mm_capped"],
                                          "transits": route.transits})
        return Label((edge.seats, False), route.end, (*edge.parent.moves, route), edge.parent.cost + route_cost(route))

    def result(self, plan=None):
        status = "feasible" if plan else "budget_exhausted" if self.incomplete else "infeasible"
        return Decision(status, plan, {**self.audit, "search": self.budget.record(),
                                       "planning_ms": (perf_counter() - self.started) * 1000,
                                       "search_complete": not self.incomplete,
                                       "budget_witnesses": self.incomplete,
                                       "eligible_goal_seats": sorted(self.goals)})

    def run(self):
        try:
            final = inventory_feasible(self.scene, self.start, self.protocol, self.cursor)
            self.audit["inventory"] = {"status": "feasible", "projected": final.ledger.record()}
            self.set_goals()
            if not self.goals:
                self.audit["selection"] = "No compatible non-buffer goal layout met the named-pose constraints"
                return self.result()
            self.budget.check(self.scene, self.start)
        except (SpatialError, BlockedMotion, SearchLimit) as error:
            self.audit["preflight"] = error_evidence(error)
            if isinstance(error, SearchLimit):
                self.incomplete.append(error.evidence)
            return self.result()

        root = Label((self.start.seats, True), self.start, (), 0.)
        tie = count()
        queue = [(self.heuristic(root.frame), next(tie), root)]
        cheapest = {root.key: 0.}
        best = None
        try:
            while queue:
                lower, _, item = heappop(queue)
                if best is not None and lower >= best.score_mm - 1e-8:
                    break
                if self.budget.samples >= self.budget.limits.samples:
                    raise SearchLimit("Motion sample budget reached")
                if isinstance(item, Edge):
                    if item.parent.cost > cheapest[item.parent.key] + 1e-8:
                        continue
                    future_floor = item.parent.cost + move_floor(self.scene, item.parent.frame, item.module, item.dock)
                    if future_floor >= cheapest.get((item.seats, False), float("inf")):
                        continue
                    label = self.check_move(item)
                    if label is not None and label.cost < cheapest.get(label.key, float("inf")):
                        cheapest[label.key] = label.cost
                        heappush(queue, (label.cost + self.heuristic(label.frame), next(tie), label))
                    continue

                if item.cost > cheapest[item.key] + 1e-8:
                    continue
                self.budget.visit()
                result = self.check_goal(item)
                if result is not None and (best is None or result.score_mm < best.score_mm):
                    best = result
                for edge in self.outgoing(item):
                    state = projected_frame(self.scene, item.frame, edge.seats)
                    optimistic = item.cost + move_floor(self.scene, item.frame, edge.module, edge.dock) + self.heuristic(state)
                    if best is None or optimistic < best.score_mm - 1e-8:
                        heappush(queue, (optimistic, next(tie), edge))
        except SearchLimit as error:
            self.incomplete.append(error.evidence)
        if best:
            self.audit["selection"] = "minimum observed deterministic score with admissible bounds"
        else:
            self.audit["selection"] = ("No plan found within the search budget" if self.incomplete
                                       else "All eligible paths in the declared search family rejected")
        return self.result(best)
