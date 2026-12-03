"""Exercise the actual localhost API, event stream, frame render and safe controls."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
from pathlib import Path
from threading import Thread
from time import monotonic, sleep
from urllib.request import Request, urlopen
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from chemclaw_v03.runtime import Runtime, atomic_write, write_json
from chemclaw_v03.server import WorkbenchServer


def json_request(origin, endpoint, body=None, key=None):
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Idempotency-Key"] = key
    raw = json.dumps(body).encode("utf-8") if body is not None else None
    with urlopen(Request(origin + endpoint, data=raw, headers=headers), timeout=20) as response:
        return json.load(response)


def event_stream(origin, run, after, seen):
    with urlopen(f"{origin}{run}/stream?after_seq={after}", timeout=30) as response:
        for line in response:
            if line.startswith(b"data:"):
                event = json.loads(line[5:])
                emitted = datetime.fromisoformat(event["wall_time_utc"])
                seen.append({"seq": event["seq"], "kind": event["kind"],
                             "client_delay_ms": (datetime.now(timezone.utc) - emitted).total_seconds() * 1000})


def until_status(origin, run, status):
    deadline = monotonic() + 40
    while monotonic() < deadline:
        state = json_request(origin, f"{run}/snapshot")
        if state["status"] == status:
            return state
        if state["status"] in {"failed", "completed", "stopped"}:
            break
        sleep(.15)
    raise AssertionError(f"Reaching {status}: last runtime status was {state['status']}")


def check(out):
    out.mkdir(parents=True, exist_ok=False)
    runtime = Runtime(out / "state")
    report = {"schema": "chemclaw.workbench-check.v1", "checks": {}}
    with WorkbenchServer(("127.0.0.1", 0), runtime) as server, ThreadPoolExecutor(max_workers=1) as reader:
        serving = Thread(target=server.serve_forever, daemon=True)
        serving.start()
        origin = f"http://127.0.0.1:{server.server_port}"
        try:
            api = f"{origin}/api/v2"
            with urlopen(origin, timeout=15) as home:
                report["checks"]["frontend_served"] = home.status == 200 and b"ChemClaw" in home.read()
            capabilities = json_request(api, "/capabilities")
            report["checks"]["simulation_capabilities"] = capabilities["mode"] == "mujoco" and capabilities["offline_only"]
            request = {"profile": "mini", "layout_id": "grid"}
            compiled = json_request(api, "/protocols/compile", request)
            report["checks"]["compiled_dag"] = compiled["valid"] and len(compiled["steps"]) == 105
            created = json_request(api, "/runs", request, "test-start")
            run_id = created["run_id"]
            run = f"/runs/{run_id}"
            report["run_id"] = run_id
            same = json_request(api, "/runs", request, "test-start")
            report["checks"]["idempotent_creation"] = same == created
            seen = []
            reading = reader.submit(event_stream, api, run, 0, seen)
            pause = json_request(api, f"{run}/control", {"action": "pause"}, "test-pause")
            paused = until_status(api, run, "paused")
            report["checks"]["runtime_pause"] = pause["status"] == "pause_requested" and paused["status"] == "paused"
            with urlopen(f"{api}{run}/frame?camera=overhead", timeout=25) as frame:
                png = frame.read()
                report["checks"]["actual_mujoco_live_frame"] = png.startswith(b"\x89PNG\r\n\x1a\n") and int(frame.headers["X-Event-Seq"]) > 0
                atomic_write(out / "preview-overhead.png", png)
            workspace = json_request(api, f"{run}/workspace")
            samples = json_request(api, f"{run}/samples")
            report["checks"]["shared_world_revision"] = (workspace["world_revision"] == samples["world_revision"]
                                                         == paused["world_revision"] and len(samples["samples"]) == 5)
            resume = json_request(api, f"{run}/control", {"action": "resume"}, "test-resume")
            report["checks"]["resume_requested"] = resume["status"] == "recovering"
            until_status(api, run, "planning")
            json_request(api, f"{run}/control", {"action": "stop"}, "test-stop")
            stopped = until_status(api, run, "stopped")
            reading.result(timeout=12)
            events = json_request(api, f"{run}/events?after_seq={paused['last_event_seq']}")
            report["checks"]["resume_and_stop_confirmed"] = {"control.resume.confirmed", "control.stop.confirmed"} <= {
                event["kind"] for event in events["events"]}
            seqs = [row["seq"] for row in seen]
            report["checks"]["sse_event_order"] = seqs == list(range(1, stopped["last_event_seq"] + 1))
            report["checks"]["reconnect_cursor"] = events["events"][0]["seq"] == paused["last_event_seq"] + 1
            timing = sorted(item["client_delay_ms"] for item in seen if item["kind"].startswith("control."))
            report["control_event_delay"] = {"samples": len(timing), "p95_observed_ms": timing[-1] if timing else None}
            report["checks"]["control_latency_sample_within_1s"] = bool(timing and timing[-1] <= 1000)
            report["received"] = seen
        finally:
            server.shutdown()
            serving.join(timeout=3)
    if runtime.worker is not None:
        runtime.worker.join(timeout=20)
    report["passed"] = all(report["checks"].values())
    write_json(out / "check.json", report)
    print(json.dumps(report["checks"], sort_keys=True), flush=True)
    return 0 if report["passed"] else 2


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    raise SystemExit(check(parser.parse_args().out))
