"""Verify completed ChemClaw campaign evidence without operating the simulator."""

import argparse
from collections import Counter
from contextlib import closing
from fractions import Fraction
import gzip
from hashlib import file_digest, sha256
import json
from math import isclose, isfinite
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import NamedTemporaryFile

import numpy as np


ROOT = Path(__file__).resolve().parents[1]
SCHEMA = 'chemclaw.release.evidence.v1'
MATRIX = (('default', 'grid'), *((f'default-repeat-{i}', 'grid') for i in range(1, 4)),
          ('services', 'services'), ('split', 'split'))
STOCK = {'ZN-STOCK': 16000, 'L-STOCK': 12000, 'WATER': 18000}
DENSITY = {'joint_deg': .375, 'jaw_mm': .125, 'object_mm': .5}
TAPE_SCHEMA = 'chemclaw.campaign.trajectory.v2'
EVENT_SCHEMA = 'chemclaw.campaign.event.v2'
COORDINATES = ('qpos', 'mocap_pos', 'mocap_quat')
ARCHIVE = 'sample.archived.committed'
RELOCATION = 'layout.placed.committed'
KINDS = {'open_vial': 'cap.parked.committed', 'close_vial': 'cap.closed.committed',
         'attach_tip': 'tip.attached.committed', 'eject_tip': 'tip.ejected.committed',
         'aspirate': 'liquid.aspirate.committed', 'dispense': 'liquid.dispense.committed',
         'mix': 'liquid.mix.committed', 'archive': ARCHIVE}
TERMINAL = {'completed', 'failed', 'stopped'}
INPUTS = ('initial_world.json', 'initial-readback.json', 'events.jsonl', 'final_world.json', 'audit.json',
          'layout.json', 'protocol.json')
FAULT_CASES = {
    'fixed_clamp_occupied': 'clamp_or_vial_location_unavailable', 'wrong_cap_identity': 'wrong_cap_identity',
    'clean_tip_missing': 'clean_tip_unavailable', 'tip_waste_full': 'tip_waste_full',
    'dock_occupied': 'occupied_destination_dock', 'cap_parking_full': 'cap_parking_full',
    'stock_below_dead_volume': 'insufficient_liquid_above_dead_volume', 'zero_dispense': 'bad_protocol_field',
    'sampling_before_aging': 'aging_time_not_met', 'no_operational_dock': 'insufficient_operational_docks_or_buffer',
    'planning_budget': 'budget_exhausted', 'unknown_vial_position': 'unable_to_resolve_required_vial',
    'process_interruption': 'application_readback_uncertain_after_process_interruption',
    'layout_revision_changed': 'layout_definition_differs_from_run_snapshot',
    'logging_transaction_failed': 'rolled_back_then_committed_verified_receipt_once',
    'workbench_disconnect_reconnect': 'cursor_resumed_exact_durable_events',
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8'))


def file_sha(path):
    with path.open('rb') as source:
        return file_digest(source, 'sha256').hexdigest()


def reference(path):
    path = path.resolve()
    return path.relative_to(ROOT).as_posix() if path.is_relative_to(ROOT) else path.as_posix()


def contained(root, relative):
    part = Path(relative)
    path = (root / part).resolve()
    require(not part.is_absolute() and path.is_relative_to(root.resolve()), f'Unsafe evidence path: {relative}')
    return path


def read_events(path):
    with path.open(encoding='utf-8') as source:
        for line in source:
            if line.strip():
                yield json.loads(line)


def exact_map(values):
    return {name: amount for name, value in values.items() if (amount := Fraction(value))}


def liquid_accounts(world):
    return [vial['liquid'] for vial in world['vials'].values()] + [world['inventory'][key] for key in ('tip_liquid', 'liquid_waste')]


def aggregate(accounts):
    amounts, sources = Counter(), Counter()
    for account in accounts:
        contents, origins = exact_map(account['amounts_nmol']), exact_map(account['source_uL'])
        require(sum(origins.values()) == account['volume_uL'] and all(x > 0 for x in (*contents.values(), *origins.values())),
                'Invalid or negative chemical balance in the reconstructed snapshot')
        amounts.update(contents)
        sources.update(origins)
    return sum(a['volume_uL'] for a in accounts), dict(amounts), dict(sources)


def expected_recipe(profile):
    """Compute the declared zero-loss fixture from its stock concentrations and recipes."""
    mini = profile == 'mini'
    samples, stock = {}, dict(STOCK)
    for batch, concentration in enumerate((32,) if mini else (32, 64, 80)):
        w_id = f'W{concentration}'
        zinc_fraction = Fraction(concentration, 80)
        stock['ZN-STOCK'] -= 3000 * zinc_fraction
        stock['WATER'] -= 3000 * (1 - zinc_fraction)
        samples[w_id] = (1500, {'zn': 1500 * concentration},
                         {'ZN-STOCK': 1500 * zinc_fraction, 'WATER': 1500 * (1 - zinc_fraction)})
        for offset, ratio in enumerate((8, 12, 16), 1):
            index = 3 * batch + offset
            zinc, ligand = 500 * concentration, ratio * 500 * concentration
            ligand_ul = Fraction(ligand, 1280)
            water_ul = 500 - ligand_ul
            stock['L-STOCK'] -= ligand_ul
            stock['WATER'] -= water_ul
            ancestry = {'ZN-STOCK': 500 * zinc_fraction, 'WATER': water_ul + 500 * (1 - zinc_fraction), 'L-STOCK': ligand_ul}
            characterize = not mini or index == 1
            retained = Fraction(9, 10) if characterize else Fraction(1)
            samples[f'S{index:02d}'] = (int(retained * 1000), {'zn': retained * zinc, 'ligand': retained * ligand},
                                       {key: retained * value for key, value in ancestry.items()})
            if characterize:
                stock['WATER'] -= 900
                child_origins = {key: value / 10 for key, value in ancestry.items()}
                child_origins['WATER'] += 900
                samples[f'C{index:02d}'] = (1000, {'zn': Fraction(zinc, 10), 'ligand': Fraction(ligand, 10)}, child_origins)
    return samples, stock


def verify_contents(world, profile):
    samples, stocks = expected_recipe(profile)
    found_stocks = {v['stock_id']: v['liquid']['volume_uL'] for v in world['vials'].values() if v['stock_id']}
    require(found_stocks == stocks and set(world['samples']) == set(samples), 'Final inventory or sample registry differs from the fixture')
    archived, slots = {}, set()
    for vial in world['vials'].values():
        location = vial['location']
        require(location['kind'] == 'slot' and (key := (location['module_id'], location['slot_id'])) not in slots,
                'A final vial has no unique physical rack slot')
        slots.add(key)
        cap = world['caps'][vial['cap_id']]
        require(cap['vial_id'] == vial['vial_id'] and cap['location'] == {'kind': 'vial', 'vial_id': vial['vial_id']},
                f'Vial {vial["vial_id"]} did not retain its original attached cap')
        if sample_id := vial['sample_id']:
            volume, amounts, origins = samples[sample_id]
            sample = world['samples'][sample_id]
            actual = vial['liquid']
            require((volume, exact_map(amounts), exact_map(origins)) ==
                    (actual['volume_uL'], exact_map(actual['amounts_nmol']), exact_map(actual['source_uL'])),
                    f'Volume, composition, or source ancestry differs for {sample_id}')
            require(sample['measurement_status'] == 'not_measured' and all(v is None for v in sample['measurements'].values()),
                    f'Unexpected measurement claim for {sample_id}')
            if sample_id.startswith(('S', 'C')):
                require(sample['process_state'] == 'prepared_and_archived_sim', f'{sample_id} did not reach archive')
                if sample_id.startswith('C'):
                    require(sample['parent_id'] == f'S{sample_id[1:]}', f'Unexpected parent for {sample_id}')
                dock = world['modules'][location['module_id']]['location']['dock_id']
                archived[sample_id] = {'volume_uL': volume, 'dock_id': dock, **location}
    require(len(slots) == len(world['caps']) == len(world['vials']), 'Vial and cap identities are not one-to-one')
    require(aggregate(liquid_accounts(world)) == (46000, {'zn': 1280000, 'ligand': 15360000}, STOCK),
            'Total liquid, components, or stock provenance do not conserve')
    inventory = world['inventory']
    tips = 15 if profile == 'mini' else 55
    require(inventory['tip_liquid']['volume_uL'] == inventory['liquid_waste']['volume_uL'] == 0
            and inventory['tips_used'] == tips and inventory['tips_available'] == 96 - tips,
            'Tip or zero-loss accounting differs from the fixture')
    return {'stock_uL': found_stocks, 'working_uL': {k: v[0] for k, v in samples.items() if k.startswith('W')},
            'archived': archived, 'total_volume_uL': 46000, 'tips_used': tips}


def check_transfer(event, before, after, step):
    if step['kind'] not in {'aspirate', 'dispense', 'mix'}:
        return
    vial = step['vial_id']
    seq = event['seq']
    volume = step['volume_uL']
    require(event['volume_uL'] == volume and event['subject_id'] == vial, f'Wrong pump target or dose at {seq}')
    old, new = before['vials'][vial]['liquid'], after['vials'][vial]['liquid']
    tip_before, tip_after = before['inventory']['tip_liquid'], after['inventory']['tip_liquid']
    if step['kind'] == 'mix':
        require(old == new and tip_before == tip_after, f'Mixing changed the ledger at {seq}')
        return
    if step['kind'] == 'aspirate':
        source, source_end, target, target_end = old, new, tip_before, tip_after
    else:
        source, source_end, target, target_end = tip_before, tip_after, old, new
    require(volume > 0 and source['volume_uL'] >= volume and source_end['volume_uL'] == source['volume_uL'] - volume
            and target_end['volume_uL'] == target['volume_uL'] + volume, f'Pump volume does not balance at {seq}')
    fraction = Fraction(volume, source['volume_uL'])
    for field in ('amounts_nmol', 'source_uL'):
        outgoing, incoming = exact_map(source[field]), exact_map(target[field])
        for key, amount in outgoing.items():
            incoming[key] = incoming.get(key, 0) + amount * fraction
        remaining = {key: amount * (1 - fraction) for key, amount in outgoing.items() if fraction != 1}
        require(exact_map(source_end[field]) == remaining and exact_map(target_end[field]) == incoming,
                f'Pump component or lineage balance differs at {seq}')


def pose_match(first, second):
    for key in COORDINATES:
        a, b = np.asarray(first[key]), np.asarray(second[key])
        if a.shape != b.shape or not np.allclose(a, b, rtol=0., atol=1e-8):
            return False
    return True


def frame_fingerprint(frames):
    """Recompute the preflight identity from applied arrays and motion metadata."""
    digest = sha256()
    for frame in frames:
        for key in COORDINATES:
            digest.update(np.asarray(frame[key], dtype='<f8').tobytes())
        metadata = {k: v for k, v in frame.items() if k not in (*COORDINATES, 'tcp_readback')}
        digest.update(json.dumps(metadata, sort_keys=True, separators=(',', ':'), allow_nan=False).encode('utf-8'))
    return digest.hexdigest()


def check_pump_marks(frames, event, step, before):
    action = step['kind']
    if action not in {'aspirate', 'dispense', 'mix'}:
        return
    expected = [action] if action != 'mix' else ['mix_aspirate', 'mix_dispense'] * step['cycles']
    marked = [(frame['t_s'], frame['mark']) for frame in frames if frame.get('mark')]
    require([mark['kind'] for _, mark in marked] == expected
            and all(mark['volume_uL'] == step['volume_uL'] and mark['tip_id'] == step['tip_id']
                    and mark['vial_id'] == step['vial_id'] for _, mark in marked),
            f'Applied pump marks disagree with the protocol at event {event["seq"]}')
    sample_id = before['vials'][step['vial_id']]['sample_id']
    if action == 'aspirate' and sample_id and sample_id.startswith('S'):
        sample = before['samples'][sample_id]
        pump_time = before['sim_time_s'] + marked[0][0]
        require(sample['ready_at_s'] <= pump_time <= sample['deadline_s'], f'{sample_id} aliquot outside its actual aging window')


def check_tape(run, event, before, after, scene_hash, preceding, index, hashes, strict):
    seq = event['seq']
    relative = event['trajectory']
    digest = hashes.get(relative)
    require(digest is not None and digest == event['trajectory_sha256'], f'Trajectory file hash differs at {seq}')
    expected_index = {'event_seq': seq, 'step_id': event['step_id'], 'trajectory': relative,
                      'sha256': digest, 'audit': event['audit']}
    require(index.get(seq) == expected_index, f'Audit index differs from the applied event at {seq}')
    raw = json.loads(gzip.decompress(contained(run, relative).read_bytes()))
    require(raw['schema'] == TAPE_SCHEMA and raw['source'] == 'applied_mujoco_readback'
            and all(raw[k] == event[k] for k in ('run_id', 'step_id', 'transaction_id'))
            and raw['scene_sha256'] == scene_hash and raw['layout_id'] == after['layout_id'],
            f'Applied trajectory identity or scene binding differs at {seq}')
    frames = raw['frames']
    require(frames and pose_match(preceding, frames[0]) and pose_match(after['motion_checkpoint'], frames[-1]),
            f'Applied trajectory does not join the adjacent checkpoints at {seq}')
    times = [frame['t_s'] for frame in frames]
    require(times[0] == 0 and all(isfinite(t) for t in times) and times == sorted(times)
            and isclose(times[-1], event['duration_s'], rel_tol=0., abs_tol=1e-7)
            and isclose(before['sim_time_s'] + times[-1], event['sim_time_s'], rel_tol=0., abs_tol=1e-7),
            f'Applied trajectory clock differs at {seq}')
    audit = event['audit']
    preflight = raw['preflight']
    proof = audit['applied_proof']
    comparison = {key: value for key, value in audit.items() if key != 'applied_proof'}
    require(audit['status'] == 'passed' and audit['original_samples'] == len(frames)
            and type(audit['interpolated_samples']) is int and audit['interpolated_samples'] >= 0
            and audit['density'] == DENSITY and audit['penetration_threshold_mm'] == .1
            and audit['method'] == 'independent_joint_space_sampled_geometry'
            and not any(audit[field] for field in ('illegal_pairs', 'unresolved_pairs', 'continuity_or_limit_issues')),
            f'Independent audit thresholds, counts, or acceptance differ at {seq}')
    verified_fk = audit.get('verified_fk_readbacks', 0)
    hash_present = sum(isinstance(frame.get('body_readback_sha256'), str)
                       and len(frame['body_readback_sha256']) == 64 for frame in frames)
    require(0 <= verified_fk <= hash_present and (not strict or verified_fk == len(frames)),
            f'Applied FK readback hash count differs at {seq}')
    require((proof == 'applied_identity_matches_dense_preflight' and comparison == preflight)
            or (proof == 'independent_dense_applied_recheck' and preflight['status'] == 'passed'),
            f'Independent preflight/apply receipt differs at {seq}')
    fingerprint = preflight.get('dense_preflight_sha256')
    if proof == 'applied_identity_matches_dense_preflight':
        require((fingerprint and frame_fingerprint(frames) == fingerprint) or (not strict and fingerprint is None),
                f'Dense preflight fingerprint differs from the applied readbacks at {seq}')
    return frames, {'tapes': 1, 'original_samples': len(frames), 'interpolated_samples': audit['interpolated_samples'],
                    'fk_hashes_verified': verified_fk, 'preflight_fingerprints_verified': int(bool(fingerprint) and proof.startswith('applied_identity')),
                    'reused_independent_audits': int(audit.get('independent_cache_hit', False))}


def failure_record(event):
    candidate = event.get('candidate')
    details = event.get('details')
    candidate = candidate if isinstance(candidate, dict) else {}
    details = details if isinstance(details, dict) else {}
    reason = event.get('reason') or candidate.get('reason')
    if event['kind'] == 'layout.candidate_rejected':
        category = 'candidate_rejected'
    elif reason == 'budget_exhausted':
        category = 'budget_exhausted'
    elif event['status'] == 'unknown' or details.get('result') == 'unknown':
        category = 'unknown'
    elif details.get('result') == 'infeasible_within_declared_model':
        category = 'infeasible_within_declared_model'
    elif event['status'] in {'rejected', 'failed'}:
        category = 'other_failure'
    else:
        return None
    return {'event_seq': event['seq'], 'phase': event['phase_id'], 'kind': event['kind'], 'category': category,
            'reason': reason, 'candidate': candidate.get('candidate'), 'failed_step': candidate.get('step_id') or event.get('step_id')}


def check_move(event, before, after, layout, intended):
    module = event['subject_id']
    source = before['modules'][module]['location']['dock_id']
    target = after['modules'][module]['location']['dock_id']
    occupied = {m['location']['dock_id'] for m in before['modules'].values()}
    require(intended and intended.pop(0) == [module, target]
            and target in layout['docks'] and target not in occupied and target not in layout['unavailable_docks']
            and event['location'] == {'kind': 'dock', 'dock_id': target},
            f'Applied relocation differs from its selected vacant dock at {event["seq"]}')
    carried = []
    for vial_id, vial in before['vials'].items():
        if vial['location']['module_id'] != module:
            continue
        moved = after['vials'][vial_id]
        cap = vial['cap_id']
        require(vial['location'] == moved['location'] and vial['liquid'] == moved['liquid']
                and before['caps'][cap]['location'] == after['caps'][cap]['location'] == {'kind': 'vial', 'vial_id': vial_id}
                and moved['position_evidence'] == 'verified_sim',
                f'Relocation changed {vial_id} identity, contents or cap linkage at {event["seq"]}')
        carried.append(vial_id)
    return {'event_seq': event['seq'], 'module': module, 'from': source, 'to': target, 'carried_vials': carried}


def inspect_run(run, profile, pattern, run_id, hashes, report):
    world = read_json(run / 'initial_world.json')
    final = read_json(run / 'final_world.json')
    plan = read_json(run / 'protocol.json')
    layout = read_json(run / 'layout.json')
    readback = read_json(run / 'initial-readback.json')
    recorded = read_json(run / 'audit.json')
    expected_steps, expected_archives, expected_work = (399, 18, 3) if profile == 'full' else (105, 4, 1)
    require(world['run_id'] == final['run_id'] == recorded['run_id'] == run_id and final['profile'] == plan['profile'] == profile
            and layout['layout_id'] == pattern == world['layout_id'] == final['layout_id']
            and plan['protocol_id'] == 'zif8_screen_v1', 'Run, layout or protocol identity differs')
    start_locations = {name: value['location']['dock_id'] for name, value in world['modules'].items()}
    require(layout['table']['size_mm'] == [1200, 1200] and layout['placements'] == start_locations
            and len(set(start_locations.values())) == len(start_locations) and set(start_locations.values()) <= set(layout['docks'])
            and not set(start_locations.values()) & set(layout['unavailable_docks']), 'Initial dock layout is inconsistent or occupied')
    scene_hash = readback['scene_sha256']
    require(final['scene_sha256'] == scene_hash and readback['audit']['status'] == 'passed'
            and len(scene_hash) == 64 and not readback['audit']['illegal_pairs'] and not readback['audit']['unresolved_pairs'],
            'Initial independent pose readback is inconsistent')
    steps = {item['id']: item for item in plan['steps']}
    require(len(steps) == len(plan['steps']) == expected_steps, 'Protocol step cardinality differs from the declared fixture')
    index = {row['event_seq']: row for row in recorded['applied']}
    require(len(index) == len(recorded['applied']), 'Duplicate application in the audit index')
    state, applied, counts = {}, set(), Counter()
    previous_frame = readback['frame']
    committed, pending_intents, transaction_ids = [], {}, set()
    moves, planned_moves, prior_seq = [], [], 0
    state_checks, failure_info, selected, archived = set(), [], [], set()
    audit_failures = {value['event_seq']: value['kind'] for value in recorded['failures']}
    failure_index, clocks, used_paths = {}, [], set()
    initial_total = aggregate(liquid_accounts(world))
    for event in read_events(run / 'events.jsonl'):
        seq = event['seq']
        kind, logic, transaction = event['kind'], event['step_id'], event['transaction_id']
        require(event['schema'] == EVENT_SCHEMA and event['run_id'] == run_id and seq == prior_seq + 1
                and isfinite(event['sim_time_s']) and event['sim_time_s'] >= state.get('sim_time_s', 0.)
                and event['world_revision'] >= state.get('world_revision', 0), f'Discontinuous run, revision or clock at {seq}')
        before = dict(state)
        state.update(event['changes'])
        require(state['last_event_seq'] == seq and state['world_revision'] == event['world_revision']
                and state['sim_time_s'] == event['sim_time_s'], f'Event delta disagrees with its header at {seq}')
        if seq == 1:
            require(kind == 'campaign.created' and state == world, 'First event does not reproduce the initial world')
        prior_seq = seq
        if failure := failure_record(event):
            failure_info.append(failure)
        if event['status'] in {'failed', 'rejected', 'unknown'}:
            failure_index[seq] = kind
        if kind == 'layout.selected':
            decision = event['decision']
            planned_moves = list(decision['relocations'])
            require(decision['method'] == 'B2' and decision['result'] == 'feasible' and decision['world_id'] == run_id
                    and decision['world_revision'] == before['world_revision'], f'Unexpected layout decision at {seq}')
            selected.append(seq)
        if kind == 'clock.advance':
            require(event['old_time_s'] == before['sim_time_s'] and event['new_time_s'] == event['sim_time_s']
                    and event['new_time_s'] > event['old_time_s'] and event['reason'], f'Bad aging clock advance at {seq}')
            clocks.append(seq)
        if kind == 'skill.intent':
            require(transaction not in pending_intents and transaction not in transaction_ids, f'Duplicate skill intent at {seq}')
            pending_intents[transaction] = logic, event['attempt']
        if not (event.get('trajectory') or kind == ARCHIVE):
            continue
        require(event['status'] == 'committed' and event['evidence'] == 'verified_sim'
                and pending_intents.pop(transaction, None) == (logic, event['attempt'])
                and transaction not in transaction_ids and logic not in committed, f'Missing or duplicate checked intent at {seq}')
        transaction_ids.add(transaction)
        step = steps.get(logic)
        if kind == RELOCATION:
            moves.append(check_move(event, before, state, layout, planned_moves))
            require(step is None, f'Relocation has a chemistry step identifier at {seq}')
        else:
            require(step is not None and kind == KINDS[step['kind']] and set(step['depends_on']) <= state_checks,
                    f'Step {logic} differs from the original ordered graph')
            check_transfer(event, before, state, step)
            state_checks.add(logic)
        if kind == ARCHIVE:
            vial = event['subject_id']
            require(vial not in archived and vial == step['vial_id'] and not event.get('trajectory'), f'Duplicate or wrong archive {vial}')
            archived.add(vial)
        else:
            frames, certified = check_tape(run, event, before, state, scene_hash, previous_frame, index, hashes, profile == 'full')
            previous_frame = frames[-1]
            applied.add(seq)
            require(event['trajectory'] not in used_paths, f'Duplicate applied trajectory file at {seq}')
            used_paths.add(event['trajectory'])
            counts.update(certified)
            if step:
                check_pump_marks(frames, event, step, before)
        committed.append(logic)
    report.update(event_count=prior_seq, failures=failure_info, classification=dict(Counter(item['category'] for item in failure_info)),
                  relocations=moves, layout_decision_count=len(selected), aging_advance_event_seqs=clocks, audit=dict(counts),
                  profile=profile, initial_placements=start_locations, scene_sha256=scene_hash, protocol_sha256=hashes['protocol.json'],
                  layout_sha256=hashes['layout.json'], observed_status=state.get('status'), progress=state.get('progress'))
    require(applied == set(index) and recorded['status'] == state['status'] and audit_failures == failure_index,
            'The audit index lost or added committed trajectories or failure events')
    require({path for path in hashes if path.startswith('trajectories/')} == used_paths,
            'Applied trajectory folder contains orphaned or missing tapes')
    require(state == final and state['done'] == committed, 'Rebuilt final world differs from its exported state or commit order')
    require(aggregate(liquid_accounts(state)) == initial_total, 'Replayed end state did not conserve liquid, components and provenance')
    require(state['status'] == 'completed' and event['kind'] == 'campaign.completed', 'Run ended without a completed campaign')
    expected_progress = {'completed_steps': expected_steps, 'total_steps': expected_steps, 'samples_archived': expected_archives,
                         'samples_total': expected_archives, 'work_completed': expected_work, 'relocations': len(moves)}
    require(state['progress'] == expected_progress and set(steps) == state_checks and len(archived) == expected_archives
            and not planned_moves and not pending_intents and bool(moves) and bool(clocks)
            and counts['tapes'] == expected_steps - expected_archives + len(moves),
            'Protocol, relocation, archive or applied-trajectory completion counts differ')
    report['ledger'] = verify_contents(state, profile)
    require({f'V-{name}' for name in report['ledger']['archived']} == archived, 'Final archive differs from committed vial IDs')


def media_check(run, run_id, count):
    for folder in (run / 'video-complete', run / 'video'):
        name = folder / 'video_index.json'
        if not name.is_file():
            continue
        media = read_json(name)
        if media['last_event_seq'] != count:
            continue
        require(media['run_id'] == run_id and media['render_source'] == 'replay_of_applied_mujoco_readbacks'
                and media['last_event_kind'] == 'campaign.completed' and media['fps'] > 0 and media['frame_count'] > 0,
                'Video index is not bound to the completed run')
        frames, seen = -1, 0
        for event, row in zip(read_events(run / 'events.jsonl'), media['events'], strict=True):
            require(event['seq'] == row['event_seq'] and row['kind'] == event['kind']
                    and row['sim_time_s'] == event['sim_time_s'] and row['wall_time_utc'] == event['wall_time_utc']
                    and row['raw_trajectory_sha256'] == event.get('trajectory_sha256')
                    and row['fast_forward'] == (event['kind'] == 'clock.advance')
                    and frames <= row['frame'] < media['frame_count'], 'Video clock or trajectory binding differs')
            frames, seen = row['frame'], seen + 1
        require(seen == count, 'Video index omitted committed events')
        sizes = {}
        for camera in ('overview', 'overhead'):
            path = contained(folder, media['cameras'][camera])
            require(path.is_file() and path.stat().st_size > 0, f'Missing {camera} MP4 for the completed run')
            sizes[camera] = path.stat().st_size
        return {'status': 'passed', 'index': reference(name), 'frames': media['frame_count'], 'fps': media['fps'],
                'event_count': count, 'encoded_bytes': sizes}
    return {'status': 'pending', 'reason': 'Waiting for both camera recordings through the final committed event'}


def inventory_files(run):
    paths = [run / name for name in INPUTS] + sorted((run / 'trajectories').glob('*.json.gz'))
    return {p.relative_to(run).as_posix(): file_sha(p) for p in paths}


def verify_run(run, case, pattern, run_id, profile, previous, receipt=None, need_video=False):
    output = {'case': case, 'layout_id': pattern, 'run_id': run_id, 'source': reference(run), 'status': 'failed'}
    try:
        hashes = inventory_files(run)
        seal = sha256(json.dumps(hashes, sort_keys=True, separators=(',', ':')).encode('utf-8')).hexdigest()
        if previous.get('input_seal_sha256') == seal and previous.get('status') == 'passed' and previous.get('source') == output['source']:
            output = dict(previous, reused_verified_evidence=True)
        else:
            inspect_run(run, profile, pattern, run_id, hashes, output)
            output.update(status='passed', input_seal_sha256=seal, reused_verified_evidence=False)
        if receipt:
            output['matrix_receipt'] = {k: receipt.get(k) for k in ('status', 'passed', 'reason', 'verified_applied_paths', 'last_event_seq')}
            require(receipt['status'] == output['observed_status'] and receipt['progress'] == output['progress']
                    and receipt['last_event_seq'] == output['event_count'] and receipt['verified_applied_paths'] == output['audit']['tapes']
                    and receipt['passed'] is True, 'Matrix receipt disagrees with the reconstructed run')
        if need_video:
            output['video'] = media_check(run, run_id, output['event_count'])
    except (OSError, ValueError, TypeError, KeyError, IndexError, EOFError, OverflowError, ArithmeticError) as error:
        output.update(status='failed', error=str(error), recorded_reason=(receipt or {}).get('reason'))
        events = run / 'events.jsonl'
        if events.is_file() and 'failures' not in output:
            try:
                output['failures'] = [item for event in read_events(events) if (item := failure_record(event))]
                output['classification'] = dict(Counter(item['category'] for item in output['failures']))
            except (ValueError, TypeError, KeyError):
                output['failure_stream_incomplete'] = True
    return output


def fault_records(path, run_id):
    if path.suffix == '.sqlite3':
        uri = f'{path.resolve().as_uri()}?mode=ro&immutable=1'
        with closing(sqlite3.connect(uri, uri=True)) as db:
            values = db.execute('SELECT event FROM events WHERE run_id = ? ORDER BY seq', (run_id,)).fetchall()
            return [json.loads(value) for value, in values]
    with_events = path / 'events.jsonl'
    return list(read_events(with_events)) if with_events.is_file() else fault_records(path.parent.parent / 'campaign.sqlite3', run_id)


def verify_fault_artifacts(root, case, observed):
    path = contained(root, observed['artifacts'])
    events = fault_records(path, observed['run_id'])
    require(events and all(e['seq'] == i and e['run_id'] == observed['run_id'] for i, e in enumerate(events, 1)),
            'Fault trace is absent or discontinuous')
    applied = [event for event in events if event.get('trajectory')]
    if case == 'process_interruption':
        state = read_json(path / 'final_world.json')
        return (not applied and not state['done'] and state['physical_state'] == 'unknown' and state['status'] == 'stopped'
                and observed['exit_code'] == 71 and observed['last_seq'] == events[-1]['seq']
                and events[-1]['reason'] == observed['reason'] and state['vials'] == events[0]['changes']['vials']
                and state['inventory'] == events[0]['changes']['inventory'])
    if case == 'layout_revision_changed':
        state = read_json(path / 'final_world.json')
        return (not applied and not state['done'] and state['status'] == 'failed' and observed['applied_paths'] == 0
                and observed['last_seq'] == events[-1]['seq'] and events[-1]['reason'] == observed['reason'])
    if case == 'logging_transaction_failed':
        return (len(applied) == 1 and applied[0]['seq'] == observed['committed_seq'] and applied[0]['kind'] == RELOCATION
                and applied[0]['trajectory_sha256'] == observed['trajectory_sha256']
                and file_sha(contained(path, applied[0]['trajectory'])) == observed['trajectory_sha256'])
    reported = observed['reconnected_seq']
    return ([e['seq'] for e in events if e['seq'] > observed['disconnect_after_seq']] == reported
            and events[-1]['kind'] == 'control.stop.confirmed' and events[-1]['changes']['status'] == 'stopped')


def verify_faults(path):
    if not path.is_file():
        return {'status': 'pending', 'source': reference(path), 'pending': list(FAULT_CASES), 'cases': []}
    doc = read_json(path)
    values = {entry['case']: entry for entry in doc['cases']}
    require(doc['schema'] == 'chemclaw.reliability.faults.v1' and len(values) == len(doc['cases']), 'Invalid fault receipt schema or duplicate case')
    results, categories = [], Counter()
    for name, reason in FAULT_CASES.items():
        if name not in values:
            results.append({'case': name, 'status': 'pending', 'expected': reason})
            continue
        item = values[name]
        observed = item.get('observed') or {}
        passed = item['passed'] is True and item['expected'] == observed.get('reason') == reason
        error = None
        if passed:
            try:
                passed = (verify_fault_artifacts(path.parent, name, observed) if 'artifacts' in observed
                          else observed.get('world_unchanged') is True)
            except (OSError, ValueError, KeyError, TypeError, IndexError, sqlite3.Error) as detail:
                passed, error = False, str(detail)
        category = {'planning_budget': 'budget_exhausted', 'unknown_vial_position': 'unknown', 'process_interruption': 'unknown',
                    'no_operational_dock': 'infeasible_within_declared_model'}.get(name, 'guard_or_recovery')
        if passed:
            categories[category] += 1
        results.append({'case': name, 'status': 'passed' if passed else 'failed', 'expected': reason,
                        'category': category, 'observed': observed, **({'error': error} if error else {})})
    failed = any(item['status'] == 'failed' for item in results) or (doc['passed'] is not True and all(name in values for name in FAULT_CASES))
    pending = [item['case'] for item in results if item['status'] == 'pending']
    return {'status': 'failed' if failed else 'pending' if pending else 'passed', 'source': reference(path),
            'sha256': file_sha(path), 'pending': pending, 'categories': dict(categories), 'cases': results}


def obstruction_witness(path, initial_placements, scene_hash=None):
    if not path.is_file():
        return {'status': 'pending', 'source': reference(path)}
    doc = json.loads(gzip.decompress(path.read_bytes()))
    initial = doc['initial_world']
    shown = {name: module['location']['dock_id'] for name, module in initial['modules'].items()}
    audit, tape = doc['audit'], doc['trajectory']
    passed = (doc['layout_id'] == 'split' and doc['status'] == audit['status'] == 'passed'
              and not audit['illegal_pairs'] and not audit['unresolved_pairs'] and not audit['continuity_or_limit_issues']
              and shown == initial_placements and len(tape['frames']) == audit['original_samples']
              and frame_fingerprint(tape['frames']) == audit['dense_preflight_sha256']
              and (scene_hash is None or tape['scene_sha256'] == scene_hash))
    return {'status': 'passed' if passed else 'failed', 'source': reference(path), 'sha256': file_sha(path),
            'scene_sha256': tape['scene_sha256'], 'initial_placements': shown, 'step_id': doc['step']['id'],
            'samples': audit['original_samples']}


def status_report(matrix_path, mini_run, fault_path, witness_path, previous):
    matrix = read_json(matrix_path) if matrix_path.is_file() else {'cases': []}
    records = {case['case']: case for case in matrix['cases']}
    require(len(records) == len(matrix['cases']) and set(records) <= {name for name, _ in MATRIX},
            'Matrix receipt contains duplicate or unexpected case IDs')
    old = {item['case']: item for item in previous.get('cases', [])}
    previous_mini = previous.get('gate2_anchor', {})
    mini = {'status': 'pending', 'source': reference(mini_run)}
    if mini_run.is_dir() and (mini_run / 'final_world.json').is_file():
        require(matrix.get('gate2_run_id', mini_run.name) == mini_run.name, 'Active matrix uses a different mini run')
        print(json.dumps({'case': 'mini', 'status': 'checking', 'run_id': mini_run.name}), flush=True)
        mini = verify_run(mini_run, 'mini', 'grid', mini_run.name, 'mini', previous_mini, need_video=True)
    cases = []
    for name, layout in MATRIX:
        record = records.get(name)
        if record is None or record['status'] not in TERMINAL:
            case = {'case': name, 'layout_id': layout, 'status': 'pending', **({'run_id': record['run_id']} if record else {})}
        else:
            print(json.dumps({'case': name, 'status': 'checking', 'run_id': record['run_id']}), flush=True)
            try:
                run_path = contained(matrix_path.parent, record['artifacts'])
                case = verify_run(run_path, name, layout, record['run_id'], 'full', old.get(name, {}), record, need_video=name == 'default')
            except (OSError, ValueError, KeyError, TypeError) as error:
                case = {'case': name, 'layout_id': layout, 'run_id': record.get('run_id'), 'status': 'failed', 'error': str(error)}
        cases.append(case)
        print(json.dumps({key: case[key] for key in ('case', 'layout_id', 'status', 'run_id', 'error') if key in case}), flush=True)
    try:
        faults = verify_faults(fault_path)
    except (OSError, ValueError, KeyError, TypeError) as error:
        faults = {'status': 'failed', 'source': reference(fault_path), 'error': str(error)}
    default = cases[0]
    accepted = {item['case']: item for item in cases if item['status'] == 'passed'}
    same_protocol = len({record['protocol_sha256'] for record in accepted.values()}) <= 1
    repeated = [case for case in accepted.values() if case['layout_id'] == 'grid']
    fixed_repeats = len({(case['layout_sha256'], case['scene_sha256']) for case in repeated}) <= 1
    distinct_runs = len({item['run_id'] for item in accepted.values()}) == len(accepted)
    accepted_layouts = [accepted[key] for key in ('default', 'services', 'split') if key in accepted]
    different_placements = len({tuple(sorted(item['initial_placements'].items())) for item in accepted_layouts}) == len(accepted_layouts)
    split = accepted.get('split')
    try:
        split_layout = (contained(matrix_path.parent, records['split']['artifacts']) / 'layout.json'
                        if split else ROOT / 'configs/layouts/split.json')
        layout = read_json(split_layout)
        require(layout.get('unavailable_docks') and layout.get('obstacles'), 'Split layout has no declared physical restriction')
        witness = obstruction_witness(witness_path, layout['placements'], split['scene_sha256'] if split else None)
    except (OSError, ValueError, KeyError, TypeError, EOFError) as error:
        witness = {'status': 'failed', 'source': reference(witness_path), 'error': str(error)}
    assertions = {'same_protocol': same_protocol, 'fixed_default_repeats': fixed_repeats,
                  'different_initial_placements': different_placements, 'unique_run_ids': distinct_runs}
    sections = [item['status'] for item in cases] + [mini['status'], faults['status'], witness['status'],
                default.get('video', {}).get('status', 'pending'), mini.get('video', {}).get('status', 'pending')]
    status = 'failed' if 'failed' in sections or not all(assertions.values()) else 'pending' if 'pending' in sections else 'passed'
    counts = Counter({kind: 0 for kind in ('candidate_rejected', 'budget_exhausted', 'unknown', 'infeasible_within_declared_model', 'other_failure')})
    for item in cases:
        counts.update(item.get('classification', {}))
    return {'schema': SCHEMA, 'status': status, 'matrix': reference(matrix_path),
            'cases_complete': len(accepted), 'cases_required': len(MATRIX), 'cases': cases,
            'pending_cases': [item['case'] for item in cases if item['status'] == 'pending'],
            'failed_cases': [item['case'] for item in cases if item['status'] == 'failed'],
            'gate2_anchor': mini, 'faults': faults, 'restricted_layout_witness': witness,
            'matrix_event_categories': dict(counts), 'comparison_checks': assertions,
            'research_advantage_required': False, 'required_planner': 'B2',
            'trajectory_verification': 'Applied hash, source identity, seam, clock, pump, and independent audit receipts'}


def write_report(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = None
    try:
        with NamedTemporaryFile(mode='w', encoding='utf-8', newline='\n', prefix='.verify-', suffix='.json',
                                dir=path.parent, delete=False) as output:
            pending = Path(output.name)
            json.dump(data, output, ensure_ascii=False, allow_nan=False, indent=2)
            output.write('\n')
        os.replace(pending, path)
    finally:
        if pending and pending.is_file():
            pending.unlink()


def main():
    evidence = ROOT / 'evidence'
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--matrix', type=Path, default=evidence / 'integration-full/validation-status.json')
    parser.add_argument('--mini-run', type=Path, default=evidence / 'integration-mini-c/runs/ZIF8-4D447E9DFDAB43CE')
    parser.add_argument('--faults', type=Path, default=evidence / 'reliability-faults-verified/checks.json')
    parser.add_argument('--split-witness', type=Path, default=evidence / 'layout/transfer-witnesses/split-retest/split/relocation.json.gz')
    parser.add_argument('--out', type=Path, default=evidence / 'release-verification/checks.json')
    parser.add_argument('--fresh', action='store_true', help='Revalidate even when receipt and input hashes match')
    parser.add_argument('--require-complete', action='store_true', help='Return code 3 while any required evidence is pending')
    args = parser.parse_args()
    identity = file_sha(Path(__file__))
    previous = {}
    if args.out.is_file():
        previous = read_json(args.out)
        if not isinstance(previous, dict) or previous.get('schema') != SCHEMA:
            parser.error('--out names an existing file that is not a verifier receipt')
    if args.fresh or previous.get('verifier_sha256') != identity:
        previous = {}
    try:
        result = status_report(args.matrix, args.mini_run, args.faults, args.split_witness, previous)
    except (OSError, ValueError, TypeError, KeyError, EOFError, sqlite3.Error) as error:
        result = {'schema': SCHEMA, 'status': 'failed', 'matrix': reference(args.matrix), 'error': str(error)}
    result['verifier_sha256'] = identity
    write_report(args.out, result)
    print(json.dumps({'status': result['status'], 'output': reference(args.out), 'pending_cases': result.get('pending_cases'),
                      'failed_cases': result.get('failed_cases'), 'error': result.get('error')}), flush=True)
    return 2 if result['status'] == 'failed' else 3 if result['status'] == 'pending' and args.require_complete else 0


if __name__ == '__main__':
    sys.exit(main())
