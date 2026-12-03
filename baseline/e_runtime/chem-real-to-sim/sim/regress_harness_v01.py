"""Re-run the frozen RUN-0009 and Harness v0.1 cases against the archived results."""

import argparse
from collections import Counter
import hashlib
import json
from math import isclose
from pathlib import Path
from zipfile import ZipFile

import mujoco
import numpy as np

from rebuild_scene import PlanningScene
from replay import read_timeline
from run_harness_rebuild import evaluate
from run_mujoco import verify
from scene import Workcell

ROOT = Path(__file__).resolve().parents[2]
FROZEN = ROOT / "baseline" / "v01"
ARCHIVE = FROZEN / "ChemClaw_Harness_Sim_v0.1.zip"
CASES = {"clear": 30, "occupied": 10, "detour": 12, "blocked": 10}


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def differences(expected, actual, path="$"):
    if isinstance(expected, dict) and isinstance(actual, dict) and expected.keys() == actual.keys():
        for key in expected:
            yield from differences(expected[key], actual[key], f"{path}.{key}")
    elif isinstance(expected, list) and isinstance(actual, list) and len(expected) == len(actual):
        for index, (a, b) in enumerate(zip(expected, actual, strict=True)):
            yield from differences(a, b, f"{path}[{index}]")
    elif type(expected) is float and type(actual) is float:
        if not isclose(expected, actual, rel_tol=1e-10, abs_tol=1e-8):
            yield {"path": path, "archived": expected, "current": actual}
    elif expected != actual:
        yield {"path": path, "archived": expected, "current": actual}


def verify_sources():
    manifest = json.loads((FROZEN / "sha256.json").read_text(encoding="utf-8"))
    mismatches = []
    for relative, expected in manifest.items():
        path = ROOT / relative
        found = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
        if expected != found:
            mismatches.append({"file": relative, "expected_sha256": expected, "actual_sha256": found})
    return len(manifest), mismatches


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / "evidence" / "baseline")
    parser.add_argument("--case", choices=CASES, action="append", help="repeat to select a subset")
    args = parser.parse_args()
    count, mismatches = verify_sources()
    timeline = read_timeline()
    cell = Workcell(timeline)
    try:
        replay = verify(cell, timeline)
    except Exception as error:
        replay = {"error": f"{type(error).__name__}: {error}"}
    write_json(args.out / "run-0009.json", replay)
    case_results = {}
    with ZipFile(ARCHIVE) as frozen:
        for scenario in dict.fromkeys(args.case or CASES):
            name = "detour-batch" if scenario == "detour" else scenario
            expected = json.loads(frozen.read(f"results/{name}.json"))["trials"]
            if [row["seed"] for row in expected] != list(range(CASES[scenario])):
                raise RuntimeError(f"Unexpected seeds in the archived {scenario} cases")
            scene = PlanningScene(cell, scenario)
            rows = []
            for reference in expected:
                seed = reference["seed"]
                try:
                    actual = evaluate(scene, seed)[2]
                except Exception as error:
                    actual = {"scenario": scenario, "seed": seed, "status": "error",
                              "reason": f"{type(error).__name__}: {error}"}
                delta = list(differences(reference, actual))
                rows.append({"archived_match": not delta, "differences": delta, **actual})
            tallies = {
                "scenario": scenario, "cases": len(rows), "archived_matches": sum(r["archived_match"] for r in rows),
                "status_counts": dict(Counter(r["status"] for r in rows)),
                "selected_docks": dict(Counter(r["selected_dock"] for r in rows if r.get("selected_dock"))),
                "carry_grids_mm": dict(Counter(
                    str(c["carry_grid_mm"]) for r in rows for c in r.get("candidates", [])
                    if r.get("selected_dock") == c.get("dock") and c.get("carry_grid_mm") is not None
                )),
            }
            write_json(args.out / f"{scenario}.json", {**tallies, "trials": rows})
            case_results[scenario] = tallies
            print(f"{scenario}: {tallies['archived_matches']}/{len(rows)} match archive", flush=True)
    summary = {
        "mujoco_version": mujoco.__version__, "numpy_version": np.__version__,
        "frozen_files_checked": count, "source_mismatches": mismatches,
        "archived_matches": sum(row["archived_matches"] for row in case_results.values()),
        "case_count": sum(row["cases"] for row in case_results.values()),
        "run_0009_workflow": replay.get("workflow"), "run_0009_error": replay.get("error"),
        "cases": case_results,
    }
    write_json(args.out / "summary.json", summary)
    return int(bool(mismatches) or "error" in replay or summary["archived_matches"] != summary["case_count"])


if __name__ == "__main__":
    raise SystemExit(main())
