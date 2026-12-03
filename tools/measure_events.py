"""Measure localhost SSE delivery latency against committed event timestamps."""

import argparse
from datetime import datetime, timezone
import json
from math import ceil
from pathlib import Path
import sys
from time import monotonic
from urllib.request import urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from chemclaw_v03.runtime import write_json


def stats(samples):
    delays = sorted(row["delay_ms"] for row in samples)
    return {"samples": len(delays), "p95_ms": delays[ceil(len(delays) * .95) - 1] if delays else None,
            "max_ms": delays[-1] if delays else None}


def measure(port, run_id, seconds, out):
    base = f"http://127.0.0.1:{port}/api/v2/runs/{run_id}"
    with urlopen(base + "/snapshot", timeout=10) as response:
        first = json.load(response)["last_event_seq"]
    cursor, rows = first, []
    deadline = monotonic() + seconds
    while monotonic() < deadline:
        with urlopen(f"{base}/stream?after_seq={cursor}", timeout=30) as response:
            for line in response:
                if line.startswith(b"data:"):
                    received = datetime.now(timezone.utc)
                    event = json.loads(line[5:])
                    if event["seq"] != cursor + 1:
                        raise ValueError(f"Nonsequential SSE delivery after {cursor}")
                    cursor = event["seq"]
                    delay = (received - datetime.fromisoformat(event["wall_time_utc"])).total_seconds() * 1000
                    if delay < 0:
                        raise ValueError("Wall-clock synchronization unavailable")
                    rows.append({"seq": cursor, "kind": event["kind"], "delay_ms": delay,
                                 "key_event": bool(event.get("trajectory")) or event["kind"] == "clock.advance"
                                 or event["kind"].startswith("control.")})
                if monotonic() >= deadline:
                    break
    key = stats([row for row in rows if row["key_event"]])
    report = {"run_id": run_id, "after_seq": first, "last_seq": cursor, "interval_s": seconds, "key_events": key,
              "all_events": stats(rows), "observed_p95_target": key["p95_ms"] is not None and key["p95_ms"] <= 1000,
              "events": rows}
    write_json(out, report)
    print(json.dumps({"key_events": key, "all_events": report["all_events"], "first_seq": first, "last_seq": cursor}), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_id")
    parser.add_argument("--port", type=int, default=8763)
    parser.add_argument("--seconds", type=float, default=135)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    measure(args.port, args.run_id, args.seconds, args.out)
