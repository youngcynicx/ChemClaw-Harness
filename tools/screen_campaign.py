"""Find full raw skill chains quickly while independently audited trials run.

Outputs are kinematic screening evidence. This tool never applies a frame or
reports a product gate as passed.
"""

import argparse
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from chemclaw_v03.motion import MotionBackend, MotionRejected
from chemclaw_v03.planning import geometry_candidates, ready_group, required_modules
from chemclaw_v03.protocol import Rejected
from chemclaw_v03.runtime import compile_campaign, write_json
from chemclaw_v03.world import layouts, pass_time, project_step


def screen(profile, layout_id, max_candidates, output):
    plan, layout, world = compile_campaign({"profile": profile, "layout_id": layout_id})
    backend = MotionBackend(layout_id)
    evidence = {"mode": "kinematic_candidate_screen", "profile": profile, "layout_id": layout_id,
                "applied": False, "independent_audit": False, "groups": []}
    while True:
        group, wake = ready_group(plan, world)
        if wake is not None:
            pass_time(world, wake)
            continue
        if group is None:
            evidence["screen_complete"] = True
            break
        steps = [step for step in plan["steps"] if step["id"] in group["step_ids"]]
        needed = required_modules(world, steps)
        record = {"id": group["id"], "passes": False, "rejections": []}
        for count, candidate in enumerate(geometry_candidates(layout, world, needed, 4), 1):
            if count > max_candidates:
                break
            screened = world
            relocations = [{"id": f"screen-{group['id']}-{i}", "kind": "relocate_module", "phase": group["phase"],
                            "module_id": move[0], "dock_id": move[1]} for i, move in enumerate(candidate.relocations, 1)]
            try:
                for step in relocations + steps:
                    next_world = project_step(screened, step, plan, layout)
                    if step["kind"] != "archive":
                        generated = backend.generate(step, screened, next_world)
                        next_world = project_step(screened, step, plan, layout, duration_s=generated.frames[-1]["t_s"])
                        next_world["motion_checkpoint"] = generated.checkpoint
                    screened = next_world
            except (MotionRejected, Rejected) as exc:
                record["rejections"].append({"step_id": step["id"], "vial_id": step.get("vial_id"),
                                             "reason": exc.reason, "details": exc.details,
                                             "placement": candidate.dock_by_module})
                continue
            record.update(passes=True, placement=candidate.dock_by_module, relocations=candidate.relocations,
                          sim_time_s=screened["sim_time_s"])
            world = screened
            break
        evidence["groups"].append(record)
        write_json(output, evidence)
        print(f"{group['id']} {'raw chain generated' if record['passes'] else 'raw chain rejected'} "
              f"({len(record['rejections'])} prior rejections)", flush=True)
        if not record["passes"]:
            evidence["screen_complete"] = False
            break
    write_json(output, evidence)
    return 0 if evidence["screen_complete"] else 2


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=("mini", "full"), default="mini")
    parser.add_argument("--layout", choices=layouts(), default="grid")
    parser.add_argument("--candidates", type=int, default=8)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    raise SystemExit(screen(args.profile, args.layout, args.candidates, args.out))
