"""Layout and operation poses for the offline ChemClaw workcell."""

from dataclasses import dataclass, field, replace
from enum import StrEnum
from math import cos, isclose, isfinite, sin, tau
from types import MappingProxyType
from typing import Mapping
from uuid import UUID, uuid4

import numpy as np

IDENTITY = ((1., 0., 0.), (0., 1., 0.), (0., 0., 1.))


class SpatialError(ValueError):
    """The requested operation has no valid spatial state."""


class StalePlan(SpatialError):
    """The world used to resolve this plan has changed."""


class Quality(StrEnum):
    KNOWN = "known"
    ESTIMATED = "estimated"
    UNKNOWN = "unknown"


class PositionStatus(StrEnum):
    PLANNED = "planned"
    OBSERVED = "observed"
    VERIFIED_SIM = "verified_sim"
    UNKNOWN = "unknown"


class Occupancy(StrEnum):
    FREE = "free"
    SEATED = "seated"
    BLOCKED = "blocked"
    UNKNOWN = "unknown"


def weakest(*qualities):
    return max(qualities, key=(Quality.KNOWN, Quality.ESTIMATED, Quality.UNKNOWN).index)


@dataclass(frozen=True)
class Pose:
    """Parent-from-child rigid transform in metres and a proper rotation matrix."""

    xyz: tuple[float, float, float] = (0., 0., 0.)
    rotation: tuple = IDENTITY

    def __post_init__(self):
        xyz, matrix = np.asarray(self.xyz, dtype=float), np.asarray(self.rotation, dtype=float)
        if (xyz.shape != (3,) or matrix.shape != (3, 3) or not np.isfinite(xyz).all()
                or not np.isfinite(matrix).all()
                or not np.allclose(matrix.T @ matrix, IDENTITY, atol=1e-8, rtol=0)
                or not isclose(float(np.linalg.det(matrix)), 1., abs_tol=1e-8)):
            raise SpatialError("Expected a finite 3D translation and a proper rotation")
        object.__setattr__(self, "xyz", tuple(map(float, xyz)))
        object.__setattr__(self, "rotation", tuple(tuple(map(float, row)) for row in matrix))

    @classmethod
    def yaw(cls, radians, xyz=(0., 0., 0.)):
        c, s = cos(radians), sin(radians)
        return cls(xyz, ((c, -s, 0.), (s, c, 0.), (0., 0., 1.)))

    def point(self, xyz):
        return np.asarray(self.rotation) @ xyz + self.xyz

    def __matmul__(self, other):
        return Pose(self.point(other.xyz), np.asarray(self.rotation) @ other.rotation)

    def inverse(self):
        inverse = np.asarray(self.rotation).T
        return Pose(inverse @ -np.asarray(self.xyz), inverse)

    def as_dict(self):
        return {"xyz_m": self.xyz, "rotation_matrix": self.rotation}


@dataclass(frozen=True)
class SourcedPose:
    pose: Pose | None
    quality: Quality
    source: str

    def __post_init__(self):
        if (self.pose is None) != (self.quality is Quality.UNKNOWN) or not self.source:
            raise SpatialError("Known and estimated poses need a transform and all poses need a source")

    def require(self, frame):
        if self.pose is None:
            raise SpatialError(f"{frame} has unknown geometry ({self.source})")
        return self.pose

    def as_dict(self):
        return {"quality": self.quality.value, "source": self.source,
                "pose": self.pose.as_dict() if self.pose else None}


@dataclass(frozen=True)
class ArmFrames:
    world_from_base: SourcedPose
    flange_from_tcp: SourcedPose
    base_from_flange: SourcedPose


@dataclass(frozen=True)
class OperationSpec:
    side: str
    approach: Pose
    target: Pose
    retreat: Pose
    quality: Quality
    source: str
    requires_seated: bool = True


@dataclass(frozen=True)
class ModuleSpec:
    id: str
    mesh_asset: str
    operations: Mapping[str, OperationSpec]
    slots: Mapping[str, Pose] = field(default_factory=dict)
    dock_interface: str | None = None
    allowed_mount_yaws: tuple[float, ...] = (0.,)
    vial_capacity_ul: int | None = None

    def __post_init__(self):
        object.__setattr__(self, "operations", MappingProxyType(dict(self.operations)))
        object.__setattr__(self, "slots", MappingProxyType(dict(self.slots)))
        object.__setattr__(self, "allowed_mount_yaws", tuple(self.allowed_mount_yaws))


@dataclass(frozen=True)
class DockSpec:
    id: str
    interface: str
    world_from_dock: SourcedPose
    dock_from_seat: SourcedPose
    allowed_mount_yaws: tuple[float, ...] = (0.,)

    def __post_init__(self):
        object.__setattr__(self, "allowed_mount_yaws", tuple(self.allowed_mount_yaws))


@dataclass(frozen=True)
class DockUse:
    status: Occupancy = Occupancy.FREE
    holder: str | None = None


@dataclass(frozen=True)
class Vial:
    id: str
    closed: bool | None
    volume_ul: int | None

    def __post_init__(self):
        if self.volume_ul is not None and (type(self.volume_ul) is not int or self.volume_ul < 0):
            raise SpatialError("Vial volume must be an integer number of µL or unknown")


@dataclass(frozen=True)
class ModuleInstance:
    id: str
    spec_id: str
    pose: SourcedPose
    status: PositionStatus
    dock: str | None = None
    mount_yaw: float = 0.
    vials: Mapping[str, Vial] = field(default_factory=dict)

    def __post_init__(self):
        if (self.status is PositionStatus.UNKNOWN) != (self.pose.quality is Quality.UNKNOWN):
            raise SpatialError("Module position status and pose availability disagree")
        if self.dock is not None and self.status is not PositionStatus.VERIFIED_SIM:
            raise SpatialError("A seated module needs a simulation-verified pose")
        object.__setattr__(self, "vials", MappingProxyType(dict(self.vials)))


@dataclass(frozen=True)
class PlanStamp:
    world_id: UUID
    revision: int


@dataclass(frozen=True)
class Target:
    module: str
    operation: str
    side: str
    frame: str
    approach: Pose
    target: Pose
    retreat: Pose
    quality: Quality
    module_status: PositionStatus
    source: str
    stamp: PlanStamp

    def as_dict(self):
        return {
            "module": self.module, "operation": self.operation, "arm": self.side, "frame": self.frame,
            "quality": self.quality.value, "module_status": self.module_status.value, "source": self.source,
            "revision": self.stamp.revision, "approach": self.approach.as_dict(),
            "target": self.target.as_dict(), "retreat": self.retreat.as_dict(),
        }


class WorldState:
    def __init__(self, bench, arms, specs, docks, *, pipette_ul=0, initially_empty_docks=()):
        self._bench = bench
        self._arms = MappingProxyType(dict(arms))
        self._specs, self._docks = self._by_id(specs), self._by_id(docks)
        empty = set(initially_empty_docks)
        if not empty <= self._docks.keys():
            raise SpatialError("Initial dock occupancy refers to an unknown dock")
        self._dock_use = {name: DockUse(Occupancy.FREE if name in empty else Occupancy.UNKNOWN)
                          for name in self._docks}
        self._modules = {}
        self._id = uuid4()
        self._revision = 0
        if type(pipette_ul) is not int or pipette_ul < 0:
            raise SpatialError("Pipette inventory must be a non-negative integer number of µL")
        self._pipette_ul = pipette_ul

    @staticmethod
    def _by_id(entries):
        entries = tuple(entries)
        result = {entry.id: entry for entry in entries}
        if len(entries) != len(result):
            raise SpatialError("Definition IDs must be unique")
        return MappingProxyType(result)

    @property
    def bench(self):
        return self._bench

    @property
    def arms(self):
        return self._arms

    @property
    def specs(self):
        return self._specs

    @property
    def docks(self):
        return self._docks

    @property
    def modules(self):
        return MappingProxyType(self._modules)

    @property
    def occupancy(self):
        return MappingProxyType(self._dock_use)

    @property
    def pipette_ul(self):
        return self._pipette_ul

    @property
    def stamp(self):
        return PlanStamp(self._id, self._revision)

    def require_current(self, stamp):
        if stamp != self.stamp:
            raise StalePlan(f"Plan revision {stamp.revision} does not match this world at revision {self._revision}")

    def register(self, instance):
        if instance.id in self._modules:
            raise SpatialError(f"Module {instance.id} already exists")
        spec = self.specs[instance.spec_id]
        if not instance.vials.keys() <= spec.slots.keys():
            raise SpatialError(f"{instance.id} refers to slots outside {spec.id}")
        if spec.vial_capacity_ul is not None and any(
            vial.volume_ul is not None and vial.volume_ul > spec.vial_capacity_ul for vial in instance.vials.values()
        ):
            raise SpatialError("Vial exceeds the nominal module capacity")
        vial_ids = [vial.id for module in self._modules.values() for vial in module.vials.values()]
        vial_ids.extend(vial.id for vial in instance.vials.values())
        if len(set(vial_ids)) != len(vial_ids):
            raise SpatialError("Vial IDs must be unique in the world")
        if instance.dock:
            nominal = self._seat(spec, instance.dock, instance.mount_yaw)
            require_pose_match(nominal.require(instance.dock), instance.pose.require(instance.id), "Dock seat")
            self._dock_use[instance.dock] = DockUse(Occupancy.SEATED, instance.id)
        self._modules[instance.id] = instance
        self._revision += 1

    def set_dock_use(self, dock, status, reason=None):
        if (self._dock_use[dock].status is Occupancy.SEATED or status is Occupancy.SEATED
                or (status is Occupancy.BLOCKED and not reason)):
            raise SpatialError("Seated occupancy follows module registration and docking. Blocked occupancy needs a reason")
        use = DockUse(status, reason)
        if self._dock_use[dock] != use:
            self._dock_use[dock] = use
            self._revision += 1

    def record_module_pose(self, module, pose, status):
        if status not in (PositionStatus.OBSERVED, PositionStatus.UNKNOWN):
            raise SpatialError("Use docking to commit a verified seating pose")
        old = self._modules[module]
        updated = replace(old, pose=pose, status=status, dock=None, mount_yaw=0.)
        if old != updated:
            if old.dock:
                self._dock_use[old.dock] = DockUse(Occupancy.UNKNOWN, "previous seating was invalidated")
            self._modules[module] = updated
            self._revision += 1

    def _seat(self, module_spec, dock, yaw):
        spec = self.docks[dock]
        if self._dock_use[dock].status is not Occupancy.FREE:
            raise SpatialError(f"{dock} is {self._dock_use[dock].status.value}")
        if module_spec.dock_interface != spec.interface or not spec.interface:
            raise SpatialError(f"{module_spec.id} is incompatible with {dock}")
        for allowed in (spec.allowed_mount_yaws, module_spec.allowed_mount_yaws):
            if not isfinite(yaw) or not any(abs((yaw - value + tau / 2) % tau - tau / 2) <= 1e-8
                                              for value in allowed):
                raise SpatialError(f"Installation yaw {yaw!r} rad is not keyed for {dock}")
        world_dock = spec.world_from_dock.require(dock)
        seat = spec.dock_from_seat.require(f"{dock}:seat")
        return SourcedPose(world_dock @ seat @ Pose.yaw(yaw),
                           weakest(spec.world_from_dock.quality, spec.dock_from_seat.quality),
                           f"{spec.world_from_dock.source}; {spec.dock_from_seat.source}")

    def plan_docking(self, module, dock, yaw=0.):
        instance = self._modules[module]
        instance.pose.require(module)
        if instance.status in (PositionStatus.PLANNED, PositionStatus.UNKNOWN):
            raise SpatialError("Relocation requires a current module pose")
        return self._seat(self.specs[instance.spec_id], dock, yaw), self.stamp

    def commit_docking(self, stamp, module, dock, measured, yaw=0.):
        self.require_current(stamp)
        expected, _ = self.plan_docking(module, dock, yaw)
        require_pose_match(expected.require(dock), measured, "Dock seat")
        old = self._modules[module]
        verified = SourcedPose(measured, expected.quality, f"MuJoCo seat readback; {expected.source}")
        updated = replace(old, pose=verified, status=PositionStatus.VERIFIED_SIM, dock=dock, mount_yaw=yaw)
        if old.dock:
            self._dock_use[old.dock] = DockUse()
        self._dock_use[dock] = DockUse(Occupancy.SEATED, module)
        self._modules[module] = updated
        self._revision += 1

    def world_from(self, frame):
        if frame == "world":
            return SourcedPose(Pose(), Quality.KNOWN, "simulator world convention")
        if frame == "bench":
            return self.bench
        kind, _, name = frame.partition(":")
        if kind == "dock":
            return self.docks[name].world_from_dock
        if kind == "module":
            return self._modules[name].pose
        if kind in ("base", "flange", "tool"):
            arm = self.arms[name]
            base = arm.world_from_base
            if kind == "base":
                return base
            flange = arm.base_from_flange
            if Quality.UNKNOWN in (base.quality, flange.quality):
                return SourcedPose(None, Quality.UNKNOWN, f"{base.source}; {flange.source}")
            pose = SourcedPose(base.pose @ flange.pose, weakest(base.quality, flange.quality),
                               f"{base.source}; {flange.source}")
            if kind == "flange":
                return pose
            tool = arm.flange_from_tcp
            if tool.pose is None:
                return tool
            return SourcedPose(pose.pose @ tool.pose, weakest(pose.quality, tool.quality),
                               f"{pose.source}; {tool.source}")
        raise SpatialError(f"Unknown frame {frame}")

    def transform(self, parent, child):
        a, b = self.world_from(parent), self.world_from(child)
        quality = weakest(a.quality, b.quality)
        pose = a.pose.inverse() @ b.pose if quality is not Quality.UNKNOWN else None
        return SourcedPose(pose, quality, f"{a.source}; {b.source}")

    def resolve(self, module, operation, frame="world"):
        instance = self._modules[module]
        definition = self.specs[instance.spec_id]
        spec = definition.operations[operation]
        if instance.status in (PositionStatus.PLANNED, PositionStatus.UNKNOWN):
            raise SpatialError(f"{module} has no current usable pose ({instance.status.value})")
        if spec.requires_seated and (instance.status is not PositionStatus.VERIFIED_SIM
                                     or definition.dock_interface is not None and instance.dock is None):
            raise SpatialError(f"{module} requires a simulation-verified support pose for {operation}")
        target_frame = self.transform(frame, f"module:{module}")
        transform = target_frame.require(module)
        quality = weakest(target_frame.quality, spec.quality)
        if quality is Quality.UNKNOWN:
            raise SpatialError(f"{operation} has unknown geometry ({spec.source})")
        return Target(module, operation, spec.side, frame, transform @ spec.approach, transform @ spec.target,
                      transform @ spec.retreat, quality, instance.status, spec.source, self.stamp)

    def commit_vial(self, stamp, module, source, destination, vial_id, added_ul):
        self.require_current(stamp)
        instance = self._modules[module]
        definition = self.specs[instance.spec_id]
        slots = definition.slots
        vial = instance.vials.get(source)
        if vial is None or vial.id != vial_id or destination not in slots:
            raise SpatialError("Vial identity or destination does not match current inventory")
        if source != destination and destination in instance.vials:
            raise SpatialError(f"Destination pocket {destination} is occupied")
        if (type(added_ul) is not int or not 0 <= added_ul <= self._pipette_ul
                or (added_ul and (vial.closed is not False or vial.volume_ul is None))):
            raise SpatialError("Dispense volume or vial contents are unavailable")
        if added_ul and definition.vial_capacity_ul is not None and vial.volume_ul + added_ul > definition.vial_capacity_ul:
            raise SpatialError("Dispense exceeds nominal vial capacity")
        contents = dict(instance.vials)
        contents.pop(source)
        contents[destination] = replace(vial, volume_ul=vial.volume_ul + added_ul) if added_ul else vial
        self._modules[module] = replace(instance, vials=contents)
        self._pipette_ul -= added_ul
        self._revision += 1

    def snapshot(self):
        return {
            "revision": self._revision, "pipette_ul": self._pipette_ul,
            "frames": {frame: self.world_from(frame).as_dict() for frame in
                       ("world", "bench", *(f"{kind}:{side}" for kind in ("base", "flange", "tool") for side in self.arms))},
            "docks": {name: {"status": use.status.value, "holder": use.holder,
                             "world_from_dock": self.docks[name].world_from_dock.as_dict(),
                             "dock_from_seat": self.docks[name].dock_from_seat.as_dict()}
                      for name, use in self._dock_use.items()},
            "modules": {name: {"spec": module.spec_id, "status": module.status.value, "dock": module.dock,
                               "mount_yaw_rad": module.mount_yaw,
                               "world_from_module": module.pose.as_dict(),
                               "vials": {slot: vars(vial) for slot, vial in module.vials.items()}}
                        for name, module in self._modules.items()},
        }


def require_pose_match(expected, measured, name):
    if (np.linalg.norm(np.subtract(expected.xyz, measured.xyz)) > 1e-5
            or not np.allclose(expected.rotation, measured.rotation, atol=1e-5, rtol=0)):
        raise SpatialError(f"{name} readback disagrees with the expected simulation pose")
