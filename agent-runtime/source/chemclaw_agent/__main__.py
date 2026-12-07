"""ChemClaw command line for offline experiment planning and delivery."""

import argparse
import importlib.util
import json
import logging
import os
from pathlib import Path
import shutil
import subprocess
import sys

from chemclaw_v032.configs import ROOT
from chemclaw_v032.protocol import Rejected, load_json
from chemclaw_v032.runtime import file_hash

from . import VERSION
from .capabilities import query_capabilities
from .model_gateway import GatewayError, gateway
from .runtime import Job
from .simulation import browser_path


def dumps(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def doctor(config, test_model=False):
    checks = {"python": sys.version.split()[0], "version": VERSION}
    problems = []
    for module in ("mujoco", "numpy", "imageio_ffmpeg"):
        present = importlib.util.find_spec(module) is not None
        checks[module] = present
        if not present:
            problems.append(module)
    manifest = load_json(ROOT / "baseline/frozen_v041b.json")
    mismatches = [name for name, digest in manifest["snapshot_sha256"].items()
                  if not (ROOT / name).is_file() or file_hash(ROOT / name) != digest]
    checks["frozen_snapshot"] = {"files": len(manifest["snapshot_sha256"]), "mismatches": mismatches}
    if mismatches:
        problems.append("frozen_snapshot")
    if checks["mujoco"]:
        try:
            from chemclaw_v032.scene import Workcell
            from chemclaw_v032.recording import FrameRenderer, ffmpeg_executable

            scene = Workcell()
            with FrameRenderer(scene, 640, 400) as renderer:
                if renderer.renderer is None:
                    problems.append("mujoco_graphics")
            checks["mujoco_graphics"] = "mujoco_graphics" not in problems
            ffmpeg = ffmpeg_executable()
            subprocess.run([ffmpeg, "-version"], check=True, capture_output=True, timeout=15)
            checks["ffmpeg"] = True
        except (OSError, ValueError, TypeError, RuntimeError, subprocess.SubprocessError):
            problems.append("mujoco_graphics_or_ffmpeg")
    node = shutil.which("node")
    try:
        result = subprocess.run([node, "-p", "typeof WebSocket === 'function' && typeof fetch === 'function'"],
                                capture_output=True, text=True, check=True, timeout=10) if node else None
        checks["node_browser_capture"] = bool(result and result.stdout.strip() == "true")
    except (OSError, subprocess.SubprocessError):
        checks["node_browser_capture"] = False
    if not checks["node_browser_capture"]:
        problems.append("node_browser_capture")
    try:
        checks["browser"] = browser_path().name
    except Rejected as exc:
        problems.append(exc.reason)
    calls = []
    try:
        model = gateway(config)
        checks["model"] = {"provider": model.config.provider, "model": model.config.model,
                           "credential_present": bool(os.getenv(model.config.api_key_env))}
        if test_model:
            model.test(lambda kind, **record: calls.append(record))
            checks["model"]["connection_test"] = "passed"
    except (GatewayError, ValueError, OSError) as exc:
        checks["model_error"] = getattr(exc, "code", "invalid_model_configuration")
        if test_model:
            problems.append(checks["model_error"])
    return {"status": "ok" if not problems else "failed", "problems": problems, "checks": checks, "model_calls": calls}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs-dir", type=Path, default=ROOT / "runs")
    parser.add_argument("--model-config", type=Path)
    parser.add_argument("--audit-cache", type=Path, help="Existing audit cache for the same frozen scene")
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("doctor")
    check.add_argument("--test-model", action="store_true")
    commands.add_parser("capabilities")
    commands.add_parser("model-test")
    for name in ("plan", "run"):
        sub = commands.add_parser(name)
        select = sub.add_mutually_exclusive_group(required=True)
        select.add_argument("--request")
        select.add_argument("--structured", type=Path)
        sub.add_argument("--size", type=int, nargs=2, default=(1280, 800), metavar=("WIDTH", "HEIGHT"))
    for name in ("resume", "status", "export"):
        sub = commands.add_parser(name)
        sub.add_argument("--run-id", required=True)
    web = commands.add_parser("serve")
    web.add_argument("--port", type=int, default=8763)
    args = parser.parse_args()
    options = {"config": args.model_config, "audit_cache": args.audit_cache}
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        if args.command == "doctor":
            summary = doctor(args.model_config, args.test_model)
            print(dumps(summary))
            return 0 if summary["status"] == "ok" else 2
        if args.command == "model-test":
            gateway(args.model_config).test(lambda kind, **data: print(dumps({"kind": kind, **data}), flush=True))
            print('{"status":"connected"}')
            return 0
        if args.command == "capabilities":
            print(dumps(query_capabilities()))
            return 0
        if args.command == "serve":
            from .web import serve
            serve(args.runs_dir, args.port, **options)
            return 0
        if args.command in {"run", "plan"}:
            job = Job.create(args.runs_dir, args.request if args.structured is None else load_json(args.structured),
                             size=args.size, **options)
            print(dumps(job.status()), flush=True)
            status = job.process(run=args.command == "run")
        else:
            job = Job.open(args.runs_dir, args.run_id, **options)
            if args.command == "export":
                print(dumps({"run_id": args.run_id, "archive": str(job.export())}))
                return 0
            if args.command == "status":
                print(dumps(job.status(detail=True)))
                return 0
            status = job.process(resume=True)
        print(dumps(status), flush=True)
        return 0 if status["status"] in ("planned", "completed") else 2
    except KeyboardInterrupt:
        return 130
    except (Rejected, GatewayError, ValueError, OSError) as exc:
        print(dumps({"status": "failed", "reason": getattr(exc, "reason", getattr(exc, "code", type(exc).__name__))}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
