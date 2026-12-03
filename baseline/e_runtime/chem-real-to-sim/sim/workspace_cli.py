"""Run and render a verified ChemClaw Harness v0.2-C/D simulation."""

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

import mujoco
import numpy as np

from replay import read_timeline
from run_mujoco import write_png
from scene import Workcell
from workspace_agent import HarnessAgent
from workspace_domain import Frame, Ledger, MIX, STOCK, Scenario, standard_protocol
from workspace_motion import Limits
from workspace_scene import WorkspaceScene

FPS = 24
W, H = 1152, 720
LEAD, TAIL = 1.15, 1.80
PLAYBACK = 1.55


def load(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def dump(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2) + "\n", encoding="utf-8")


def run(args):
    scenario = Scenario.from_dict(load(args.scenario)) if args.scenario else Scenario()
    protocol = load(args.protocol) if args.protocol else standard_protocol().as_dict()
    out = args.out
    out.mkdir(parents=True, exist_ok=True)
    agent = HarnessAgent(scenario)
    initial = agent.observe_scene()
    parsed = agent.compile_protocol(protocol)
    dump(out / "scene_before.json", initial)
    dump(out / "module_catalog.json", agent.query_modules())
    dump(out / "scenario.json", scenario.as_dict())
    dump(out / "protocol.json", protocol)
    dump(out / "compiled_protocol.json", parsed)
    if parsed["status"] != "compiled":
        print(json.dumps(parsed))
        return 2
    limits = Limits(layouts=args.layout_budget, samples=args.sample_budget, astar_per_plane=args.astar_budget)
    decision = agent.plan_workspace(parsed["protocol_id"], args.method, limits)
    dump(out / "decision.json", decision)
    if not decision.get("plan_id"):
        print(json.dumps({"status": decision["status"], "proof": decision["evidence"]["selection"],
                          "world_unchanged": initial == agent.observe_scene()}))
        return 2
    plan_id = decision["plan_id"]
    dump(out / "validation.json", agent.validate_plan(plan_id))
    execution = agent.execute_simulated_plan(plan_id, capture_trace=True, limits=limits,
                                             interrupt_after_samples=args.interrupt_after_samples)
    if "trace" in execution:
        dump(out / "trace.json", execution.pop("trace"))
    dump(out / "execution.json", execution)
    if execution.get("run_id"):
        dump(out / "verification.json", agent.verify_result(execution["run_id"]))
    dump(out / "old_plan.json", agent.validate_plan(plan_id))
    evidence = execution["evidence"]
    print(json.dumps({"status": execution["status"], "layout": decision["plan"]["target_layout"],
                      "metrics": evidence.get("execution_metrics"), "ledger": evidence.get("end", {}).get("ledger")},
                     ensure_ascii=False, indent=2))
    return 0 if execution["status"] == "completed" else 2


def deserialize_frame(raw):
    state = dict(raw)
    ledger = dict(state.pop("ledger"))
    for key in ("stock_ul", "sample_ul"):
        ledger[key] = tuple(ledger[key])
    for key in ("left", "right", "seats", "sample_slots", "tip"):
        if state[key] is not None:
            state[key] = tuple(state[key])
    state["positions"] = tuple(tuple(row) for row in state["positions"])
    return Frame(**state, ledger=Ledger(**ledger))


def stage_sequence(rows):
    labels = []
    active = "Ready | Initial Dock arrangement"
    for row in rows:
        segment, phase = row["segment"], row["phase"]
        if segment.startswith("reconstruction"):
            name = segment.split(":")[1]
            active = ("Reconfigure | Move the 20 mL stock module" if name == STOCK
                      else "Reconfigure | Move the 2 mL mixing module")
        elif phase.startswith("aspirate"):
            active = "Aspirate | Left arm draws stock into the empty pipette"
        elif phase.startswith("dispense"):
            active = "Dispense | Left arm doses the staged sample vial"
        elif phase.startswith(("pick", "place")):
            active = ("Finish | Right arm seats the filled vial" if row["frame"]["ledger"]["sample_ul"][0]
                      else "Stage | Right arm presents an empty sample vial")
        labels.append(active)
    return labels


def make_ticks(rows):
    end = rows[-1]["t_s"]
    intervals = np.arange(0., LEAD + end / PLAYBACK + TAIL, 1. / FPS)
    clamped = np.clip((intervals - LEAD) * PLAYBACK, 0., end)
    indices = np.searchsorted([row["t_s"] for row in rows], clamped, side="right") - 1
    values = stage_sequence(rows)
    for video_t, index in zip(intervals, indices, strict=True):
        row = rows[index]
        state, phase = row["frame"], row["phase"]
        if video_t < LEAD:
            label, camera = "Start | Stock and mixing modules at their initial Docks", "workspace_top"
        elif video_t > LEAD + end / PLAYBACK:
            completed = state["held"] is None and row["phase"].endswith("home") and row["segment"] == "protocol"
            label = "Endpoint | Read back final Docks and liquid ledger" if completed else "Endpoint | Last applied simulator state"
            camera = "workspace_top"
        else:
            label, camera = values[index], "workspace"
            if phase.startswith(("aspirate_enter", "aspirate_withdraw")) or phase == "aspirate":
                if state["seats"][1]:
                    camera = f"close_{state['seats'][1]}"
            elif phase.startswith(("dispense_enter", "dispense_withdraw")) or phase == "dispense":
                if state["seats"][0]:
                    camera = f"close_{state['seats'][0]}"
        stock_a, stock_b = state["ledger"]["stock_ul"]
        sample = sum(state["ledger"]["sample_ul"])
        tip = state["ledger"]["tip_ul"]
        balance = f"Stock A  {stock_a} uL     Stock B  {stock_b} uL     Pipette  {tip} uL     Sample  {sample} uL"
        seats = "   ".join(f"{label_name} {dock or 'in motion'}" for label_name, dock in
                           zip(("Mixing", "Stock"), state["seats"], strict=True))
        yield int(index), camera, label, balance, seats


def caption_filter(ticks, fonts):
    font, bold = ("regular.ttf", "bold.ttf") if fonts else (None, None)

    def add_text(value, x, y, size, color="white", which=font, interval=None):
        # Labels are generated from the scene and have no FFmpeg filter syntax.
        text = value.replace("\\", "\\\\").replace("'", "\\'").replace(":", "\\:").replace("%", "\\%")
        parts = [f"text='{text}'", f"x={x}", f"y={y}", f"fontsize={size}", f"fontcolor={color}"]
        if which:
            parts.append(f"fontfile={which}")
        if interval:
            start, stop = interval
            parts.append(f"enable='between(t,{start:.6f},{stop:.6f})'")
        return "drawtext=" + ":".join(parts)

    filters = ["drawbox=x=0:y=0:w=iw:h=74:color=0x141d24@0.97:t=fill",
               "drawbox=x=0:y=ih-97:w=iw:h=97:color=0x141d24@0.97:t=fill",
               "drawbox=x=0:y=ih-98:w=iw:h=1:color=0x77aaa8@0.82:t=fill",
               add_text("CHEMCLAW HARNESS", 31, 10, 13, "0x8ccfc6", bold),
               add_text("Workspace reconfiguration and liquid transfer", 30, 28, 28, "white", bold),
               add_text("MuJoCo  |  v0.2-C/D", "w-tw-31", 17, 15, "0xc0ccd1")]
    for col, x, y, size, color, which in ((2, 31, 638, 22, "white", bold),
                                          (3, 31, 674, 17, "0xa8dbd3", font),
                                          (4, "w-tw-31", 647, 15, "0xd8e0e3", font)):
        first = 0
        for i in range(1, len(ticks) + 1):
            if i == len(ticks) or ticks[first][col] != ticks[i][col]:
                filters.append(add_text(ticks[first][col], x, y, size, color, which,
                                        (first / FPS - 1e-6, i / FPS - 1e-6)))
                first = i
    return ",".join(filters)


def draw(scene, renderer, rows, index, camera):
    row = rows[index]
    frame = deserialize_frame(row["frame"])
    scene.apply(scene.data, frame, row["q_left_rad"], row["q_right_rad"], render=True)
    renderer.update_scene(scene.data, camera=camera)
    return renderer.render()


def render(args):
    trace = load(args.trace)
    if trace.get("schema_version") != 1 or not trace.get("samples"):
        raise ValueError("Expected a saved v0.2-C/D simulation trace")
    rows = trace["samples"]
    scene = WorkspaceScene(Workcell(read_timeline()), Scenario.from_dict(trace["scenario"]))
    ticks = list(make_ticks(rows))
    out = args.out.resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    executable = args.ffmpeg or shutil.which("ffmpeg")
    if not executable:
        raise ValueError("Provide an FFmpeg executable with libx264 and drawtext support")
    executable = shutil.which(executable) or str(Path(executable).resolve())
    with tempfile.TemporaryDirectory(prefix="harness_video_", dir=out.parent) as work:
        scratch = Path(work)
        font_dir = Path(os.environ.get("SystemRoot", "C:/Windows")) / "Fonts"
        font_choices = ((font_dir / "segoeui.ttf", font_dir / "segoeuib.ttf"),
                        (Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
                         Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")))
        found = next((paths for paths in font_choices if all(path.is_file() for path in paths)), None)
        if found:
            for path, name in zip(found, ("regular.ttf", "bold.ttf"), strict=True):
                shutil.copyfile(path, scratch / name)
        filter_path = scratch / "captions.txt"
        filter_path.write_text(caption_filter(ticks, found), encoding="utf-8")
        command = [executable, "-hide_banner", "-loglevel", "error", "-y",
                   "-f", "rawvideo", "-pix_fmt", "rgb24", "-s:v", f"{W}x{H}", "-framerate", str(FPS),
                   "-i", "-", "-filter_threads", "2", "-filter_script:v", "captions.txt",
                   "-an", "-c:v", "libx264", "-threads", "3", "-crf", "19",
                   "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(out)]
        with mujoco.Renderer(scene.model, height=H, width=W) as renderer:
            if args.stills:
                args.stills.mkdir(parents=True, exist_ok=True)
                for suffix, idx in (("before", 0), ("after", len(rows) - 1)):
                    write_png(args.stills / f"layout_{suffix}.png", draw(scene, renderer, rows, idx, "workspace_top"))
                for name in ("module_seated", "aspirate", "dispense"):
                    idx = next((i for i, row in enumerate(rows) if row["event"] and row["event"]["event"] == name), None)
                    if idx is not None:
                        camera = "workspace" if name == "module_seated" else f"close_{rows[idx]['frame']['seats'][name == 'aspirate']}"
                        write_png(args.stills / f"{name}.png", draw(scene, renderer, rows, idx, camera))
            with subprocess.Popen(command, cwd=scratch, stdin=subprocess.PIPE, stderr=subprocess.PIPE) as process:
                broken = False
                try:
                    previous, pixels = None, None
                    for index, camera, *_ in ticks:
                        key = (index, camera)
                        if key != previous:
                            pixels = draw(scene, renderer, rows, index, camera).tobytes()
                            previous = key
                        process.stdin.write(pixels)
                except BrokenPipeError:
                    broken = True
                finally:
                    process.stdin.close()
                error = process.stderr.read().decode("utf-8", errors="replace")
                if process.wait() != 0 or broken:
                    raise RuntimeError(f"FFmpeg could not render the simulation: {error}")
    print(f"{out.name}: {len(ticks)} frames at {FPS} fps")
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(required=True)
    simulate = commands.add_parser("simulate", help="compile, execute and verify one offline simulation")
    simulate.add_argument("--scenario", type=Path)
    simulate.add_argument("--protocol", type=Path)
    simulate.add_argument("--method", choices=("joint", "geometry", "fixed"), default="joint")
    simulate.add_argument("--layout-budget", type=int, default=Limits().layouts)
    simulate.add_argument("--sample-budget", type=int, default=Limits().samples)
    simulate.add_argument("--astar-budget", type=int, default=Limits().astar_per_plane)
    simulate.add_argument("--interrupt-after-samples", type=int)
    simulate.add_argument("--out", type=Path, required=True)
    simulate.set_defaults(entry=run)
    replay = commands.add_parser("render", help="encode an MP4 from a saved MuJoCo trace")
    replay.add_argument("--trace", type=Path, required=True)
    replay.add_argument("--out", type=Path, required=True)
    replay.add_argument("--ffmpeg")
    replay.add_argument("--stills", type=Path)
    replay.set_defaults(entry=render)
    args = parser.parse_args()
    raise SystemExit(args.entry(args))


if __name__ == "__main__":
    main()
