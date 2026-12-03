"""Versioned scene and protocol inputs for the offline workspace compiler."""

from dataclasses import asdict, dataclass, replace
from hashlib import sha256
import json
from math import isfinite, pi

import numpy as np

import layout as lab
from harness_standard import CARRIER, GRASP_TCP, SEAT_Z, SPEC, vial_origins
from harness_v02_specs import MIX, STOCK, mixing_spec, vertical_target
from spatial_api import (DockSpec, ModuleInstance, ModuleSpec, Occupancy, Pose, PositionStatus,
                         Quality, SourcedPose, SpatialError, Vial, WorldState)

MODULES = (MIX, STOCK)
SAMPLES = tuple(f"sample-{slot}" for slot in vial_origins())
STOCK_SLOTS = ("A", "B")
STOCK_FLOOR = (CARRIER["height_mm"] + lab.STOCK_SEAT_MM) * .001
STOCK_INSERTION = .031
TIP_CAPACITY_UL = 1000
ACTIONS = {"pick": ("R", MIX), "place": ("R", MIX),
           "aspirate": ("L", STOCK), "dispense": ("L", MIX)}


@dataclass(frozen=True)
class Dock:
    id: str
    xy_mm: tuple[int, int]
    max_payload_mm: tuple[int, int, int]
    buffer: bool = False

    def accepts(self, module, yaw_deg=0):
        # The asymmetric pair of locating pins only mates at relative yaw zero.
        return yaw_deg % 360 == 0 and all(
            actual <= limit for actual, limit in zip(PAYLOAD_MM[module], self.max_payload_mm, strict=True)
        )


# Full envelopes include the side grasp (carrier extends from -96 to +122 mm).
PAYLOAD_MM = {MIX: (218, 115, 61), STOCK: (218, 115, 72)}
DEFAULT_DOCKS = (
    Dock("D0", (-30, -253), (218, 115, 65)),
    Dock("D1", (150, -114), (218, 115, 65)),
    Dock("D2", (-242, -113), (218, 115, 90)),
    Dock("D3", (-84, -374), (218, 115, 90)),
    Dock("D4", (-78, 59), (218, 115, 90), buffer=True),
    Dock("D5", (265, -276), (218, 115, 65)),
)
FIXED_LAYOUT = ("D0", "D2")


@dataclass(frozen=True)
class Obstacle:
    id: str
    xy_mm: tuple[float, float]
    size_mm: tuple[float, float, float]
    base_z_mm: float = 0.

    def __post_init__(self):
        if (not isinstance(self.id, str) or not self.id or len(self.xy_mm) != 2 or len(self.size_mm) != 3
                or not all(isfinite(v) for v in (*self.xy_mm, *self.size_mm, self.base_z_mm))
                or self.base_z_mm < 0
                or not all(v > 0 for v in self.size_mm)):
            raise ValueError("Obstacle needs an ID, finite bench XY and positive XYZ dimensions")
        object.__setattr__(self, "xy_mm", tuple(self.xy_mm))
        object.__setattr__(self, "size_mm", tuple(self.size_mm))


@dataclass(frozen=True)
class Scenario:
    id: str = "demo"
    start: tuple[str, str] = ("D3", "D4")
    blocked: tuple[str, ...] = ()
    obstacles: tuple[Obstacle, ...] = ()
    stock_ul: tuple[int, int] = (16200, 15300)
    stock_closed: tuple[bool, bool] = (False, False)
    docks: tuple[Dock, ...] = DEFAULT_DOCKS

    def __post_init__(self):
        docks = {dock.id: dock for dock in self.docks}
        if (len(docks) != len(self.docks) or not 4 <= len(docks) <= 6
                or len(self.start) != 2 or len(set(self.start)) != 2
                or not set(self.start + self.blocked) <= docks.keys() or set(self.start) & set(self.blocked)
                or len(set(self.blocked)) != len(self.blocked)):
            raise ValueError("Need four to six unique Docks, two distinct starting seats and disjoint known blocked Docks")
        if not all(docks[dock].accepts(module) for module, dock in zip(MODULES, self.start, strict=True)):
            raise ValueError("A starting module exceeds its Dock install envelope")
        if (len(self.stock_ul) != len(STOCK_SLOTS) or len(self.stock_closed) != len(STOCK_SLOTS)
                or any(type(v) is not int or not 0 <= v <= 20000 for v in self.stock_ul)
                or any(type(v) is not bool for v in self.stock_closed)
                or len({obstacle.id for obstacle in self.obstacles}) != len(self.obstacles)):
            raise ValueError("Invalid stock inventory or duplicate obstacles")
        for dock in self.docks:
            if (len(dock.xy_mm) != 2 or len(dock.max_payload_mm) != 3
                    or not all(isfinite(n) for n in (*dock.xy_mm, *dock.max_payload_mm))
                    or min(dock.max_payload_mm) <= 0):
                raise ValueError("Invalid Dock geometry")

    def as_dict(self):
        return asdict(self)

    @classmethod
    def from_dict(cls, raw):
        raw = dict(raw)
        for key in ("start", "blocked", "stock_ul", "stock_closed"):
            if key in raw:
                raw[key] = tuple(raw[key])
        if "obstacles" in raw:
            raw["obstacles"] = tuple(Obstacle(**item) for item in raw["obstacles"])
        if "docks" in raw:
            raw["docks"] = tuple(Dock(item["id"], tuple(item["xy_mm"]), tuple(item["max_payload_mm"]),
                                      item.get("buffer", False)) for item in raw["docks"])
        return cls(**raw)


@dataclass(frozen=True)
class Ledger:
    stock_ul: tuple[int, int]
    sample_ul: tuple[int, ...] = (0,) * len(SAMPLES)
    tip_ul: int = 0

    @property
    def total(self):
        return sum(self.stock_ul) + sum(self.sample_ul) + self.tip_ul

    def record(self):
        return {"stock_ul": dict(zip(STOCK_SLOTS, self.stock_ul, strict=True)),
                "sample_ul": dict(zip(SAMPLES, self.sample_ul, strict=True)), "tip_ul": self.tip_ul,
                "total_ul": self.total, "units": "uL"}


def updated(items, index, value):
    return items[:index] + (value,) + items[index + 1:]


@dataclass(frozen=True)
class Frame:
    left: tuple
    right: tuple
    jaw: float
    seats: tuple[str | None, str | None]
    positions: tuple[tuple, tuple]
    sample_slots: tuple[str | None, ...]
    ledger: Ledger
    held: str | None = None
    grip: str | None = None
    tip: tuple[str, str] | None = None

    def tcp(self, side):
        return self.left if side == "L" else self.right

    def geometry_key(self):
        return (self.left, self.right, self.jaw, self.seats, self.positions, self.sample_slots,
                self.held, self.grip, self.tip)

    def move(self, side, position):
        return replace(self, **{"left" if side == "L" else "right": tuple(map(float, position))})

    def sample_at(self, slot):
        return next((name for name, pocket in zip(SAMPLES, self.sample_slots, strict=True) if pocket == slot), None)


def module_specs():
    operations = {"carrier_grasp": mixing_spec().operations["carrier_grasp"]}
    slots = {slot: Pose((lab.STOCK_POCKETS_MM[slot][0] * .001,
                         lab.STOCK_POCKETS_MM[slot][1] * .001, STOCK_FLOOR)) for slot in STOCK_SLOTS}
    mouth = lab.STOCK_BOTTLE.glass_height_mm * .001
    for name, local in slots.items():
        x, y, z = local.xyz
        operations[f"aspirate:{name}"] = vertical_target(
            "L", (x, y, z + mouth - STOCK_INSERTION), .078, .078,
            "rack_20ml CAD, nominal neck and axial 31 mm stock-tip insertion")
    return (mixing_spec(), ModuleSpec(STOCK, "rack_20ml.stl", operations, slots,
                                     SPEC["interface"], vial_capacity_ul=20000))


class SpatialWorkspace:
    """Reuse A/B's local targets, keyed seats and module/vial registry for projected states."""

    def __init__(self, scenario, bench, arms):
        self.scenario, self.bench, self.arms = scenario, bench, arms
        self.modules = {module.id: module for module in module_specs()}
        self.docks = {dock.id: dock for dock in scenario.docks}
        self.seats = {dock.id: (dock.xy_mm[0] * .001, dock.xy_mm[1] * .001, SEAT_Z)
                      for dock in scenario.docks}
        self.specs = tuple(DockSpec(
            dock.id, SPEC["interface"],
            SourcedPose(bench.pose @ Pose((*self.seats[dock.id][:2], 0.0)), Quality.ESTIMATED,
                        "scenario Dock parameters in the nominal bench frame"),
            SourcedPose(Pose((0., 0., SEAT_Z)), Quality.KNOWN, "standard_dock.json seating plane")
        ) for dock in scenario.docks)
        self.targets = {}

    def project(self, frame):
        world = WorldState(self.bench, self.arms, self.modules.values(), self.specs,
                           pipette_ul=frame.ledger.tip_ul, initially_empty_docks=self.docks)
        for blocked in self.scenario.blocked:
            world.set_dock_use(blocked, Occupancy.BLOCKED, "occupied Dock geometry")
        for index, module in enumerate(MODULES):
            dock = frame.seats[index]
            vials = (
                {slot: Vial(name, False, volume)
                 for name, slot, volume in zip(SAMPLES, frame.sample_slots, frame.ledger.sample_ul, strict=True)
                 if slot is not None}
                if module == MIX else
                {slot: Vial(f"stock-{slot}", closed, volume) for slot, closed, volume in
                 zip(STOCK_SLOTS, self.scenario.stock_closed, frame.ledger.stock_ul, strict=True)}
            )
            position = tuple(np.subtract(frame.right, GRASP_TCP)) if frame.held == module else frame.positions[index]
            if dock and not self.docks[dock].accepts(module):
                raise SpatialError(f"{module} exceeds {dock} install envelope")
            world.register(ModuleInstance(
                module, module, SourcedPose(self.bench.pose @ Pose(position), Quality.ESTIMATED, "bench pose in simulation"),
                PositionStatus.VERIFIED_SIM if dock else PositionStatus.OBSERVED, dock, vials=vials))
        return world

    def target(self, frame, module, name):
        key = (frame.seats, frame.positions, frame.held if frame.held in MODULES else None, module, name)
        if key not in self.targets:
            self.targets[key] = self.project(frame).resolve(module, name, "bench")
        return self.targets[key]

    def can_install(self, frame, module, dock):
        return (dock not in self.scenario.blocked and dock not in frame.seats and self.docks[dock].accepts(module))

    def support(self, frame, module, dock):
        if not self.can_install(frame, module, dock):
            raise SpatialError(f"{dock} is occupied, blocked or incompatible with {module}")
        seat, _ = self.project(frame).plan_docking(module, dock)
        return (self.bench.pose.inverse() @ seat.require(dock)).xyz


@dataclass(frozen=True)
class Step:
    action: str
    module: str
    slot: str
    ul: int = 0
    vial: str | None = None

    @property
    def operation(self):
        return f"{self.action}:{self.slot}"


@dataclass(frozen=True)
class Protocol:
    steps: tuple[Step, ...]

    @property
    def id(self):
        return sha256(json.dumps(self.as_dict(), sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:20]

    def as_dict(self):
        return {"schema_version": 1, "steps": [asdict(step) for step in self.steps]}

    @classmethod
    def parse(cls, data):
        if (not isinstance(data, dict) or set(data) != {"schema_version", "steps"}
                or type(data["schema_version"]) is not int or data["schema_version"] != 1
                or not isinstance(data["steps"], list) or not data["steps"]):
            raise ValueError("Expected schema_version 1 and a nonempty steps list")
        steps = []
        for index, row in enumerate(data["steps"]):
            if not isinstance(row, dict) or not {"action", "module", "slot"} <= row.keys() <= {
                "action", "module", "slot", "ul", "vial"
            }:
                raise ValueError(f"Step {index}: invalid fields")
            step = Step(**row)
            if not isinstance(step.action, str) or step.action not in ACTIONS or not isinstance(step.slot, str):
                raise ValueError(f"Step {index}: expected a supported action and string slot")
            if step.module != ACTIONS[step.action][1]:
                raise ValueError(f"Step {index}: module is incompatible with {step.action}")
            slots = STOCK_SLOTS if step.module == STOCK else tuple(map(str, range(len(lab.SAMPLE_POCKETS_MM))))
            if step.slot not in slots:
                raise ValueError(f"Step {index}: unknown slot {step.slot}")
            liquid = step.action in ("aspirate", "dispense")
            if (type(step.ul) is not int or (step.ul <= 0 if liquid else step.ul != 0)
                    or (step.vial is not None if liquid else step.vial not in SAMPLES)):
                raise ValueError(f"Step {index}: liquid actions need positive integer uL, vial actions need a vial ID")
            steps.append(step)
        return cls(tuple(steps))


def standard_protocol(*, stock="A", ul=120, source="2", buffer="0", destination="1"):
    return Protocol.parse({"schema_version": 1, "steps": [
        {"action": "pick", "module": MIX, "slot": source, "vial": "sample-2"},
        {"action": "place", "module": MIX, "slot": buffer, "vial": "sample-2"},
        {"action": "aspirate", "module": STOCK, "slot": stock, "ul": ul},
        {"action": "dispense", "module": MIX, "slot": buffer, "ul": ul},
        {"action": "pick", "module": MIX, "slot": buffer, "vial": "sample-2"},
        {"action": "place", "module": MIX, "slot": destination, "vial": "sample-2"},
    ]})


def liquid_surface_m(bottle, ul):
    inner_radius = (bottle.body_diameter_mm / 2 - bottle.wall_mm) * .001
    return bottle.bottom_mm * .001 + ul * 1e-9 / (pi * inner_radius ** 2)


def transition(frame, step, scenario):
    """Project one discrete action. The live executor commits only after physical readback."""
    if step.action in ("pick", "place"):
        index = SAMPLES.index(step.vial)
        if step.action == "pick":
            if frame.held is not None or frame.sample_slots[index] != step.slot:
                raise SpatialError(f"{step.vial} cannot be picked from {step.slot}")
            return replace(frame, held=step.vial, sample_slots=updated(frame.sample_slots, index, None))
        if frame.held != step.vial or frame.sample_at(step.slot) is not None:
            raise SpatialError(f"{step.vial} cannot be placed at occupied/unavailable pocket {step.slot}")
        return replace(frame, held=None, sample_slots=updated(frame.sample_slots, index, step.slot))
    if frame.held is not None and frame.held not in MODULES:
        raise SpatialError("Liquid operation requires the right arm to have released the sample")
    ledger = frame.ledger
    if step.action == "aspirate":
        index = STOCK_SLOTS.index(step.slot)
        remaining = ledger.stock_ul[index] - step.ul
        if scenario.stock_closed[index] or remaining < 0 or ledger.tip_ul + step.ul > TIP_CAPACITY_UL:
            raise SpatialError(f"Stock {step.slot} is closed, depleted or exceeds tip capacity")
        tip_height = lab.STOCK_BOTTLE.glass_height_mm * .001 - STOCK_INSERTION
        if liquid_surface_m(lab.STOCK_BOTTLE, remaining) <= tip_height:
            raise SpatialError(f"Stock {step.slot} level after aspiration is below the nominal tip")
        result = replace(ledger, stock_ul=updated(ledger.stock_ul, index, remaining), tip_ul=ledger.tip_ul + step.ul)
    else:
        sample = frame.sample_at(step.slot)
        if sample is None or step.ul > ledger.tip_ul:
            raise SpatialError(f"Dispense at {step.slot} requires an open sample and sufficient tip liquid")
        index = SAMPLES.index(sample)
        volume = ledger.sample_ul[index] + step.ul
        if volume > 2000:
            raise SpatialError("Dispense exceeds the nominal 2 mL container capacity")
        result = replace(ledger, sample_ul=updated(ledger.sample_ul, index, volume), tip_ul=ledger.tip_ul - step.ul)
    if result.total != ledger.total:
        raise AssertionError("Liquid inventory must be conserved")
    return replace(frame, ledger=result)
