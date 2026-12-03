"""Replay the ChemClaw workflow against the RUN-0009 event timestamps."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
import logging
from pathlib import Path
import re
import sys
from threading import local

ROOT = Path(__file__).resolve().parents[1]
PROJECT = ROOT / "project"
sys.path.insert(0, str(PROJECT))
import chem_demo as demo

RUN_LOG = ROOT / "data" / "records" / "RUN-0009.log"
RUN_INDEX = ROOT / "data" / "reference" / "hardware-run-index.json"
STEP_ID = r"S\d+(?:\.\d+)?(?:–S\d+)?"
STEP_DETAIL = re.compile(rf"^({STEP_ID})\s+(.+)$")
CAP_RESULT = re.compile(r"^联动完成，夹爪旋转 ([+-]\d+)°，右臂 Z 位移 ([+-]\d+(?:\.\d+)?) mm$")


@dataclass(frozen=True)
class CapObservation:
    angle_deg: int
    lift_mm: float


@dataclass(frozen=True)
class Command:
    step: str
    side: str
    point: str
    action: demo.Action | str
    start: float
    end: float
    cap: CapObservation | None = None


@dataclass(frozen=True)
class Timeline:
    commands: tuple[Command, ...]
    duration: float
    windows: dict[str, tuple[float, float]]


def phase_steps(phase):
    if isinstance(phase, demo.ParallelWindow):
        return phase.left + phase.right
    return phase


def read_timeline(path=RUN_LOG):
    """Bind timed log entries to the current execution plan and fail on plan drift."""
    starts = {}
    details = defaultdict(list)
    cap_results = []
    windows = {}
    origin = finish = None
    for line in path.read_text(encoding="utf-8").splitlines():
        stamp, _, message = line.partition(" ")
        message = message.strip()
        if message == "S1":
            origin = datetime.fromisoformat(stamp)
        if origin is None:
            continue
        seconds = (datetime.fromisoformat(stamp) - origin).total_seconds()
        if re.fullmatch(STEP_ID, message):
            if message in starts:
                raise ValueError(f"{path.name}: repeated step {message}")
            starts[message] = seconds
        elif match := STEP_DETAIL.fullmatch(message):
            details[match[1]].append((seconds, match[2]))
        elif match := CAP_RESULT.fullmatch(message):
            cap_results.append((seconds, CapObservation(int(match[1]), float(match[2]))))
        elif message.startswith("并行开始 "):
            name = message.removeprefix("并行开始 ").split("，", 1)[0]
            windows[name] = [seconds]
        elif message.startswith("并行完成 "):
            windows[message.removeprefix("并行完成 ")].append(seconds)
        elif message == "实机时序完成至 S83":
            finish = seconds

    phases = demo.execution_plan()
    steps = {step.name for phase in phases for step in phase_steps(phase)}
    expected_windows = {phase.name for phase in phases if isinstance(phase, demo.ParallelWindow)}
    if finish is None or steps != starts.keys() or set(windows) != expected_windows:
        raise ValueError(f"{path.name}: steps or parallel windows differ from the execution plan")
    if any(len(bounds) != 2 or bounds[0] >= bounds[1] for bounds in windows.values()):
        raise ValueError(f"{path.name}: invalid parallel window timestamps")

    commands = []
    current = dict(demo.INITIAL_POINTS)
    for index, phase in enumerate(phases):
        if isinstance(phase, demo.ParallelWindow):
            start, end = windows[phase.name]
            if any(not start <= starts[step.name] <= end for step in phase_steps(phase)):
                raise ValueError(f"{phase.name}: step timestamp is outside the recorded window")
            if any(current[point[0]] != point for point in phase.start_points):
                raise ValueError(f"{phase.name}: branch start points differ from the plan")
            branches = (phase.left, phase.right)
        else:
            next_phase = phases[index + 1] if index + 1 < len(phases) else None
            if isinstance(next_phase, demo.ParallelWindow):
                end = windows[next_phase.name][0]
            elif next_phase:
                end = starts[next_phase[0].name]
            else:
                end = finish
            branches = (phase,)

        for branch in branches:
            for step_index, step in enumerate(branch):
                step_end = starts[branch[step_index + 1].name] if step_index + 1 < len(branch) else end
                expected = []
                for point in step.path:
                    side = point[0]
                    source = current[side]
                    label = point + demo.POINT_LABELS[point]
                    prefix = f"确认停稳在 {label}" if source == point else f"{source} → {label}（"
                    expected.append((prefix, side, point, point))
                    current[side] = point
                for action in step.actions:
                    if isinstance(action, demo.Check | demo.PumpCommand):
                        side = "L"
                    else:
                        side = "R"
                    expected.append((demo.describe(action), side, current[side], action))

                recorded = details[step.name]
                if len(expected) != len(recorded):
                    raise ValueError(f"{step.name}: expected {len(expected)} commands, got {len(recorded)}")
                for command_index, ((prefix, side, point, action), (start, message)) in enumerate(
                    zip(expected, recorded, strict=True)
                ):
                    command_end = recorded[command_index + 1][0] if command_index + 1 < len(recorded) else step_end
                    if not message.startswith(prefix) or not starts[step.name] <= start <= command_end <= step_end:
                        raise ValueError(f"{step.name}: command or time differs from plan: {message}")
                    cap = None
                    if isinstance(action, demo.CapCommand):
                        observed = [(time, value) for time, value in cap_results if start <= time <= command_end]
                        if len(observed) != 1:
                            raise ValueError(f"{step.name}: expected one recorded cap motion")
                        command_end, cap = observed[0]
                    # Checks have no geometry. Confirmation of a tip always belongs to the left pump.
                    if not isinstance(action, demo.Check):
                        commands.append(Command(step.name, side, point, action, start, command_end, cap))

    return Timeline(tuple(sorted(commands, key=lambda command: command.start)), finish,
                    {name: tuple(bounds) for name, bounds in windows.items()})


FAULTS = {
    "pump-s59": ("S59", "寄存器 0x020D 未收到有效应答"),
    "arrival-s66": ("S66", "位置误差 0.305 mm"),
}


class FaultCell(demo.OfflineCell):
    """Inject the two archived failure conditions before the affected action commits."""

    def __init__(self, fault):
        super().__init__()
        self.fault = fault
        self.step = local()

    def report(self, event, item, *args):
        if event == "step.started":
            self.step.name = item.name

    def move(self, destination, speed):
        if self.fault == "arrival-s66" and self.step.name == "S66" and destination == "R10":
            raise RuntimeError(FAULTS[self.fault][1])
        super().move(destination, speed)

    def pump_action(self, command):
        if self.fault == "pump-s59" and self.step.name == "S59":
            raise TimeoutError(FAULTS[self.fault][1])
        super().pump_action(command)


def check_workflow():
    """Run the original workflow and verify both failure boundaries."""
    logging.getLogger(demo.__name__).setLevel(logging.CRITICAL)
    cell = demo.OfflineCell()
    cell.prepare()
    final = demo.run_sequence(cell)
    cell.verify_finished()
    failed_steps = {}
    for fault, (step, reason) in FAULTS.items():
        test_cell = FaultCell(fault)
        test_cell.prepare()
        try:
            demo.run_sequence(test_cell, report=test_cell.report)
        except RuntimeError as error:
            if not str(error).startswith(f"{step} 中止") or reason not in str(error):
                raise
            if not test_cell.cancelled.is_set():
                raise RuntimeError(f"{step}: missing cancellation") from error
            failed_steps[fault] = step
        else:
            raise RuntimeError(f"{step}: expected cancellation")
    return {
        "final_step": final,
        "raw_steps": len(demo.STEPS),
        "dispatched_steps": sum(len(phase_steps(phase)) for phase in demo.execution_plan()),
        "dispensed_ul": cell.delivered,
        "home_points": dict(cell.points_at),
        "fault_stops": failed_steps,
    }


@dataclass
class ProcessState:
    """Discrete prop ownership and the two simulated liquid transfers."""

    bottles: dict
    closed: dict
    rotary: str | None
    parallel: str | None
    tips: dict
    tip: str | None
    source: str | None
    carried_ul: int
    aspirated_ul: dict
    dispensed_ul: int

    @classmethod
    def initial(cls):
        return cls(
            {"A": "R02", "B": "R10", "child": "R13"},
            {"A": True, "B": True, "child": False},
            None, None, {"T1": "rack", "T2": "rack"}, None, None, 0, {"A": 0, "B": 0}, 0,
        )

    def update(self, command):
        point, action = command.point, command.action
        if isinstance(action, str):
            if point in demo.TIP_PRESS_POINTS:
                tip = {"L02": "T1", "L13": "T2"}[point]
                if self.tip or self.tips[tip] != "rack":
                    raise RuntimeError(f"{command.step}: tip pickup state mismatch")
                self.tips[tip] = "pipette"
                self.tip = tip
        elif isinstance(action, demo.JawCommand):
            self.update_grip(point, action)
        elif isinstance(action, demo.CapCommand):
            bottle = self.parallel
            if bottle is None or self.closed[bottle] != (action.delta_z > 0):
                raise RuntimeError(f"{command.step}: cap state mismatch")
            self.closed[bottle] = action.delta_z < 0
        elif isinstance(action, demo.PumpCommand):
            self.update_pump(action)

    def update_grip(self, point, action):
        if action.device == demo.ROTARY:
            if action.opening:
                if self.rotary in ("A", "B", "child_cap"):
                    bottle = "child" if self.rotary == "child_cap" else self.rotary
                    self.bottles[bottle] = point
                self.rotary = None
            else:
                self.rotary = {"R02": "A", "R10": "B", "R13": "child", "R17": "child_cap"}[point]
                if self.rotary != "child_cap":
                    self.bottles[self.rotary] = "rotary"
        elif action.opening:
            self.bottles[self.parallel] = "rotary"
            self.parallel = None
        else:
            self.parallel = self.rotary
            self.bottles[self.parallel] = point

    def update_pump(self, action):
        if not self.tip:
            raise RuntimeError("Pump action requires an attached tip")
        if action is demo.PumpCommand.ASPIRATE:
            self.source = self.parallel
            if self.source not in self.aspirated_ul or self.closed[self.source] or self.carried_ul:
                raise RuntimeError("Aspiration requires an open source bottle and an empty pipette")
            self.carried_ul = action.volume
            self.aspirated_ul[self.source] += action.volume
        elif action is demo.PumpCommand.DISPENSE:
            if self.carried_ul != action.volume or self.closed["child"]:
                raise RuntimeError("Dispense volume or child bottle state mismatch")
            self.dispensed_ul += action.volume
            self.carried_ul = 0
            self.source = None
        else:
            if self.carried_ul:
                raise RuntimeError("Cannot discard a tip containing liquid")
            self.tips[self.tip] = "waste"
            self.tip = None
