"""Re-audit saved applied ChemClaw trajectories from a run export."""

import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from chemclaw_v03.audit import TrajectoryAuditor
from chemclaw_v03.recording import read_trajectory, scene_digest, schedule
from chemclaw_v03.scene import Workcell


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8'))


def audit_run(run_dir, *, limit=None, event_sequences=(), event_file=None):
    with (event_file or run_dir / 'events.jsonl').open(encoding='utf-8') as stream:
        events = [json.loads(line) for line in stream if line.strip()]
    readback = read_json(run_dir / 'initial-readback.json')
    world = read_json(run_dir / 'initial_world.json')
    run_id = world['run_id']
    scene = Workcell(world['layout_id'])
    digest = scene_digest(scene)
    initial_digest = readback.get('scene_sha256')
    if initial_digest != digest:
        raise ValueError('Run initial readback uses a different scene and geometry revision')

    rows = schedule(scene, run_dir, events, run_id=run_id, fps=1, speed=1., initial_frame=readback['frame'])
    applied = [row for row in rows if row.tape]
    available = {row.event['seq'] for row in applied}
    missing = set(event_sequences) - available
    if missing:
        raise ValueError(f'Events have no applied trajectory: {sorted(missing)}')
    chosen = [row for row in applied if not event_sequences or row.event['seq'] in event_sequences]
    auditor = TrajectoryAuditor(scene)
    report = []
    for row in chosen[:limit]:
        trace = read_trajectory(row.tape.path)
        result = auditor.evaluate(trace['frames'])
        report.append({'event_seq': row.event['seq'], 'step_id': trace['step_id'], 'trajectory_sha256': row.tape.digest,
                       'audit': result})
        print(json.dumps({'event_seq': row.event['seq'], 'step_id': trace['step_id'], 'status': result['status'],
                          'original_samples': result['original_samples'], 'interpolated_samples': result['interpolated_samples']}), flush=True)
    coverage = len(report) == len(applied)
    passed = all(item['audit']['status'] == 'passed' for item in report)
    return {'schema': 'chemclaw.campaign.independent-replay.v2', 'run_id': run_id, 'scene_sha256': digest,
            'status': 'passed' if passed and coverage and report else 'partial' if passed else 'failed',
            'audit_coverage_complete': coverage, 'trajectory_count': len(applied), 'audited': report}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--limit', type=int, help='Audit only the first N traces and label the result partial')
    parser.add_argument('--seq', dest='event_sequences', action='append', type=int, default=[],
                        help='Repeat to select exact applied event sequences and label the result partial')
    parser.add_argument('--events', type=Path, help='Use a complete-prefix JSONL event snapshot from an active run')
    args = parser.parse_args()
    if args.limit is not None and args.limit <= 0:
        parser.error('--limit must be positive')
    result = audit_run(args.run, limit=args.limit, event_sequences=args.event_sequences, event_file=args.events)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open('x', encoding='utf-8') as target:
        json.dump(result, target, allow_nan=False, ensure_ascii=False, indent=2)
        target.write('\n')
    return 2 if result['status'] == 'failed' else 0


if __name__ == '__main__':
    raise SystemExit(main())
