"""Sampled Cartesian motion planning for one vertical-tool FR3 branch."""

from dataclasses import dataclass
from heapq import heappop, heappush
from itertools import count, product
from math import ceil

import numpy as np

from harness_standard import CRUISE, GRASP_TCP, MOTION, resolved_points
from rebuild_scene import CLOSED_JAW, OPEN_JAW, TABLE_BOUNDS

SAMPLE = MOTION["collision_sample_mm"] * .001
MAX_SAMPLE_DELTA = np.deg2rad(12)
NEIGHBORS = tuple(p for p in product((-1, 0, 1), repeat=2) if p != (0, 0))


class Infeasible(RuntimeError):
    """No route in the allowed vertical-grasp search space."""


@dataclass(frozen=True)
class Frame:
    tcp: np.ndarray
    module: np.ndarray
    q: np.ndarray
    jaw: float


@dataclass
class Plan:
    dock: str | None
    start: np.ndarray
    goal: np.ndarray | None
    phases: list
    candidates: list
    operations: dict


def distance(a, b):
    return float(np.linalg.norm(a - b))


def length(points):
    return sum(distance(a, b) for a, b in zip(points, points[1:]))


class Sweep:
    def __init__(self, scene, fixed_module, side="R", jaw=OPEN_JAW):
        self.scene, self.fixed, self.side, self.jaw = scene, fixed_module, side, jaw
        self.cache = {}
        self.issue = ""

    def frame(self, tcp):
        key = tuple(np.round(tcp, 8))
        if key not in self.cache:
            pose = tcp - GRASP_TCP if self.fixed is None else self.fixed
            q = self.scene.check(self.side, tcp, pose, self.jaw)
            frame = None if q is None else Frame(tcp, pose, q, self.jaw)
            self.cache[key] = frame, self.scene.last_issue
        frame, self.issue = self.cache[key]
        return frame

    def segment(self, a, b):
        n = max(1, ceil(distance(a, b) / SAMPLE))
        output = []
        for point in np.linspace(a, b, n + 1):
            frame = self.frame(point)
            if frame is None:
                return None
            if output and np.max(np.abs(frame.q - output[-1].q)) > MAX_SAMPLE_DELTA:
                self.issue = f"{self.side} discontinuous joint branch"
                return None
            output.append(frame)
        return output

    def route(self, points):
        output = [self.frame(points[0])]
        for a, b in zip(points, points[1:]):
            frames = self.segment(a, b)
            if frames is None:
                raise Infeasible(self.issue)
            output.extend(frames[1:])
        return output


def lattice_path(sweep, start, goal, spacing, budget):
    """2D A* on a fixed-height plane, with swept collision checks on edges."""
    tie = count()
    root = (0, 0)
    queue = [(distance(start, goal), next(tie), 0.0, root)]
    costs = {root: 0.0}
    parent = {}
    visits = 0

    def point(index):
        return start + np.array((index[0] * spacing, index[1] * spacing, 0.0))

    while queue and visits < budget:
        _, _, cost, index = heappop(queue)
        if cost > costs[index] + 1e-10:
            continue
        visits += 1
        here = point(index)
        if distance(here, goal) <= spacing * 1.45 and sweep.segment(here, goal):
            chain = [here]
            while index in parent:
                index = parent[index]
                chain.append(point(index))
            return [*reversed(chain), goal], visits

        for dx, dy in NEIGHBORS:
            target = (index[0] + dx, index[1] + dy)
            nxt = point(target)
            xmin, xmax, ymin, ymax = TABLE_BOUNDS
            if not (xmin <= nxt[0] <= xmax and ymin <= nxt[1] <= ymax):
                continue
            advance = cost + distance(here, nxt)
            if advance >= costs.get(target, float("inf")) or sweep.segment(here, nxt) is None:
                continue
            costs[target] = advance
            parent[target] = index
            heappush(queue, (advance + distance(nxt, goal), next(tie), advance, target))
    return None, visits


def shortcut(sweep, route):
    result = [route[0]]
    cursor = 0
    while cursor < len(route) - 1:
        for nxt in range(len(route) - 1, cursor + 1, -1):
            if sweep.segment(route[cursor], route[nxt]):
                break
        else:
            nxt = cursor + 1
        result.append(route[nxt])
        cursor = nxt
    return result


def transfer(sweep, start, end):
    for endpoint in (start, end):
        if sweep.frame(endpoint) is None:
            raise Infeasible(sweep.issue)
    lifts = []
    failed = []
    for height in sorted({max(z, start[2], end[2]) for z in CRUISE}):
        high_start, high_end = (np.array((*point[:2], height)) for point in (start, end))
        if sweep.segment(start, high_start) is None or sweep.segment(high_end, end) is None:
            failed.append(sweep.issue)
            continue
        if sweep.segment(high_start, high_end):
            return [start, high_start, high_end, end], "direct", 0, None
        lifts.append((high_start, high_end))
        failed.append(sweep.issue)

    visited = 0
    for grid in MOTION["search_grids"]:
        routes = []
        spacing = grid["step_mm"] * .001
        for high_start, high_end in lifts:
            middle, count_visited = lattice_path(sweep, high_start, high_end, spacing, grid["max_nodes_per_height"])
            visited += count_visited
            if middle:
                paths = [start, *shortcut(sweep, middle), end]
                routes.append((length(paths), paths))
        if routes:
            return min(routes, key=lambda item: item[0])[1], "A*", visited, grid["step_mm"]
    reasons = ", ".join(dict.fromkeys(x for x in failed if x))
    raise Infeasible(f"no sampled path after {visited} A* expansions ({reasons})")


def operational_checks(scene, dock):
    points = resolved_points(dock)
    for side, route in (("L", ("L07", "L08", "L09")), ("R", ("R12", "R13", "R12"))):
        check = Sweep(scene, dock, side)
        try:
            check.route([points[name] for name in route])
        except Infeasible as err:
            raise Infeasible(f"{side} operation at the shared pocket: {err}") from err
    return points


def jaw_transition(scene, tcp, module, start, end):
    frames = []
    for jaw in np.linspace(start, end, 6)[1:]:
        q = scene.check("R", tcp, module, jaw)
        if q is None:
            raise Infeasible(scene.last_issue)
        frames.append(Frame(tcp, module, q, jaw))
    return frames


def compile_plan(scene, start):
    issue = scene.module_issue(start)
    if issue:
        return Plan(None, start, None, [], [{"status": "reject", "stage": "start", "reason": issue}], {})
    home = scene.homes["R"]
    at_source = start + GRASP_TCP
    entry = Sweep(scene, start)
    try:
        approach, in_mode, in_nodes, _ = transfer(entry, home, at_source)
        close_jaw = jaw_transition(scene, at_source, start, OPEN_JAW, CLOSED_JAW)
    except Infeasible as err:
        return Plan(None, start, None, [], [{"status": "reject", "stage": "pickup", "reason": str(err)}], {})

    choices = []
    outcomes = []
    for name, dock in scene.docks.items():
        issue = scene.module_issue(dock)
        if issue:
            outcomes.append({"dock": name, "status": "reject", "stage": "layout", "reason": issue})
            continue
        stage = "operation"
        try:
            operations = operational_checks(scene, dock)
            stage = "carry"
            grip = Sweep(scene, None, jaw=CLOSED_JAW)
            at_dock = dock + GRASP_TCP
            carry, carrying_mode, carrying_nodes, carry_grid = transfer(grip, at_source, at_dock)
            stage = "release"
            open_jaw = jaw_transition(scene, at_dock, dock, CLOSED_JAW, OPEN_JAW)
            stage = "retreat"
            exit_motion = Sweep(scene, dock)
            retreat, out_mode, out_nodes, _ = transfer(exit_motion, at_dock, home)
            frames = [("approach", entry.route(approach)), ("close", close_jaw), ("carry", grip.route(carry)),
                      ("open", open_jaw), ("retreat", exit_motion.route(retreat))]
        except Infeasible as err:
            outcomes.append({"dock": name, "status": "reject", "stage": stage, "reason": str(err)})
            continue
        score = length(approach) + length(carry) + length(retreat)
        outcomes.append({
            "dock": name, "status": "feasible", "travel_mm": round(score * 1000, 2),
            "carry_method": carrying_mode, "carry_grid_mm": carry_grid,
            "expanded_nodes": in_nodes + carrying_nodes + out_nodes,
            "approach_method": in_mode, "retreat_method": out_mode,
            "carry_tcp_waypoints_mm": [(point * 1000).tolist() for point in carry],
        })
        choices.append((score, name, dock, frames, operations))
    if not choices:
        return Plan(None, start, None, [], outcomes, {})
    _, name, dock, frames, operations = min(choices, key=lambda choice: choice[:2])
    return Plan(name, start, dock, frames, outcomes, operations)
