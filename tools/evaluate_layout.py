"""Evaluate and render the three nominal v0.3 physical layout candidates."""

import argparse
import csv
import gzip
from hashlib import sha256
from html import escape
from itertools import combinations
import json
from math import ceil
from pathlib import Path
import sys

import mujoco
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from chemclaw_v03.configs import LAYOUTS  # noqa: E402
from chemclaw_v03.protocol import compile_protocol  # noqa: E402
from chemclaw_v03.recording import png_bytes  # noqa: E402
from chemclaw_v03.scene import Workcell  # noqa: E402
from chemclaw_v03.world import initial_world, project_step  # noqa: E402

MM = .001
PALETTE = {'operation': '#3d706b', 'storage': '#6a7079', 'buffer': '#625b87', 'arm': '#c4a979'}


def rect(xy, size, positive_x=0.):
    x, y = xy
    hw, hd = np.asarray(size) / 2
    return x - hw, x + hw + positive_x, y - hd, y + hd


def overlap(a, b):
    return min(a[1], b[1]) - max(a[0], b[0]), min(a[3], b[3]) - max(a[2], b[2])


def fixture_bounds(scene):
    config = scene.describe()
    dock_size = scene.standard['dock']['size_mm'][:2]
    width = dock_size[0]
    projection = scene.standard['carrier']['grip']
    handle_extension = projection['center_mm'][0] + projection['size_mm'][0] / 2 - width / 2
    dock_rects = {name: rect(entry['xy_mm'], dock_size) for name, entry in config['docks'].items()}
    station_rects = {}
    for name, entry in config['stations'].items():
        centre = np.asarray(entry['xy_mm']) + np.asarray(entry.get('footprint_offset_mm', (0., 0.)))
        station_rects[name] = rect(centre, entry['size_mm'][:2])
    for name, entry in config['bases'].items():
        # Conservative mount footprint, separate from the articulated robot envelope.
        station_rects[name] = rect(entry['xy_mm'], (144, 144))
    rack_rects = {
        name: rect(config['docks'][dock]['xy_mm'], dock_size, handle_extension)
        for name, dock in config['placements'].items()
    }
    obstacle_rects = {entry['id']: rect(entry['xyz_mm'][:2], entry['size_mm'][:2]) for entry in config['obstacles']}
    occupied = set(config['placements'].values())
    problems = []
    all_bounds = {**dock_rects, **station_rects, **rack_rects, **obstacle_rects}
    for name, (xmin, xmax, ymin, ymax) in all_bounds.items():
        if min(xmin, ymin) < -600 or max(xmax, ymax) > 600:
            problems.append({'kind': 'table_bounds', 'fixture': name, 'aabb_mm': all_bounds[name]})
    pairs = list(combinations(dock_rects, 2)) + list(combinations(station_rects, 2)) + list(combinations(rack_rects, 2))
    pairs += [(a, b) for a in station_rects for b in (*dock_rects, *rack_rects, *obstacle_rects)]
    pairs += [(a, b) for a in rack_rects for b in (*obstacle_rects, *dock_rects) if b != config['placements'][a]]
    for a, b in pairs:
        dx, dy = overlap(all_bounds[a], all_bounds[b])
        if dx > .1 and dy > .1:
            problems.append({'kind': 'mount_overlap', 'fixtures': [a, b], 'overlap_mm': [dx, dy]})
    empty = sorted(set(dock_rects) - occupied - set(scene.layout['unavailable_docks']))
    if not empty:
        problems.append({'kind': 'no_usable_empty_dock'})
    return all_bounds, empty, problems


def ik_line(scene, side, start, lift_mm):
    steps = max(1, ceil(lift_mm / 5))
    q_previous = None
    try:
        for z in np.linspace(0., lift_mm * MM, steps + 1):
            q = scene.solve(side, start + (0, 0, z))
            if q_previous is not None and max(abs(q - q_previous)) > np.deg2rad(12):
                return False
            q_previous = q
    except ValueError:
        return False
    return True


def dock_rows(scene):
    representatives = {'stock2': 'M01', 'work3': 'M03', 'sample9': 'M04'}
    rows, point_rows = [], []
    for dock, item in scene.docks.items():
        origin, _ = scene.dock_pose(dock)
        carrier = origin + scene.table_basis @ scene.local_offset('M01', 'grip')
        for pattern, module in representatives.items():
            left = right = 0
            for i, vial in enumerate(scene.modules[module]['vials'], 1):
                position = origin + scene.table_basis @ scene.slot_offset(module, i)
                spec = scene.bottle_spec(vial)
                ltarget = position + (0., 0., (spec['glass_height_mm'] - 12) * MM)
                rtarget = position + scene.local_offset(vial, 'body')
                left_ok = ik_line(scene, 'L', ltarget, 55)
                right_ok = ik_line(scene, 'R', rtarget, 55)
                left += left_ok
                right += right_ok
                point_rows.append({'dock': dock, 'rack_pattern': pattern, 'slot': i,
                                   'x_mm': scene.to_table(position)[0] / MM,
                                   'y_mm': scene.to_table(position)[1] / MM,
                                   'left_ik': left_ok, 'right_ik': right_ok})
            rows.append({'dock': dock, 'role': item['role'], 'rack_pattern': pattern,
                         'slots': len(scene.modules[module]['vials']),
                         'left_liquid_ik': left, 'right_vial_ik': right,
                         'right_carrier_ik': ik_line(scene, 'R', carrier, 85),
                         'obstructed': dock in scene.layout['unavailable_docks']})
    return rows, point_rows


def station_rows(scene):
    tests = (
        ('clamp', 'R', 53, 55), ('clamp', 'R', 32, 55), ('cap_parking', 'R', 7.5, 55),
        ('tip_rack', 'L', 0, 50), ('tip_waste', 'L', 0, 50), ('liquid_waste', 'L', 63, 50),
    )
    rows = []
    for station, side, rise_mm, travel_mm in tests:
        count = scene.stations[station]['slots']
        failed = [i for i in range(1, count + 1)
                  if not ik_line(scene, side, scene.station_pose(station, i)[0] + (0, 0, rise_mm * MM), travel_mm)]
        rows.append({'station': station, 'arm': side, 'slots': count, 'approach_mm': travel_mm,
                     'tcp_height_above_seat_mm': rise_mm, 'failed_slots': failed})
    return rows


def write_csv(path, rows):
    with path.open('w', encoding='utf-8', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=tuple(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def top_svg(scene, bounds, point_rows):
    config = scene.describe()
    parts = ['<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1300 1380">',
             '<rect width="1300" height="1380" rx="30" fill="#f7f8f6"/>',
             f'<text x="50" y="55" font-family="sans-serif" font-size="30" font-weight="700" fill="#223232">{escape(config["label"])}</text>',
             '<text x="50" y="91" font-family="sans-serif" font-size="19" fill="#374a4c">1200 × 1200 mm · table_v03 · rear at top</text>',
             '<rect x="50" y="115" width="1200" height="1200" fill="#e0e4e4" stroke="#4b6162" stroke-width="3"/>']

    def shape(bound, colour, label, *, dashed=False):
        x1, x2, y1, y2 = bound
        x, y = 650 + x1, 715 - y2
        dash = ' stroke-dasharray="8 6"' if dashed else ''
        parts.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{x2-x1:.1f}" height="{y2-y1:.1f}" rx="8" fill="{colour}" fill-opacity=".77" stroke="#4c5c61" stroke-width="1.8"{dash}/>')
        if label:
            parts.append(f'<text x="{x+10:.1f}" y="{y+21:.1f}" font-family="sans-serif" font-size="17" font-weight="700" fill="#fff">{escape(label)}</text>')

    for y in range(145, 1315, 30):
        parts.append(f'<path d="M55 {y} H1245" stroke="#bac5c6" stroke-width="1"/>')
    owners = {dock: module for module, dock in config['placements'].items()}
    for dock, item in config['docks'].items():
        blocked = dock in scene.layout['unavailable_docks']
        owner = owners.get(dock)
        shape(bounds[owner or dock], '#a3634d' if blocked else PALETTE[item['role']],
              f'{dock} {owner or ("blocked" if blocked else "empty")}', dashed=not owner)
    for name, item in config['stations'].items():
        shape(bounds[name], '#576968', name.replace('_', ' '))
    for name in config['bases']:
        shape(bounds[name], PALETTE['arm'], f'FR3 {name}')
    for row in point_rows:
        owner = owners.get(row['dock'])
        if owner is None or config['modules'][owner]['pattern'] != row['rack_pattern']:
            continue
        colour = '#61cf9c' if row['left_ik'] and row['right_ik'] else '#edc15d' if row['left_ik'] or row['right_ik'] else '#e98b74'
        x, y = 650 + row['x_mm'], 715 - row['y_mm']
        parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="8.2" fill="{colour}" stroke="#203335" stroke-width="1.8"/>')
    parts.append('<text x="50" y="1360" font-family="sans-serif" font-size="18" fill="#374a4c">Green · both IK approaches    Amber · one arm only    Red · unavailable    Dashed · unoccupied</text>')
    return '\n'.join(parts + ['</svg>']) + '\n'


def assess(layout, out, *, render, export):
    scene = Workcell(layout)
    bounds, empty, problems = fixture_bounds(scene)
    rows, points = dock_rows(scene)
    stations = station_rows(scene)
    capacity = {
        'modules': len(scene.modules), 'vials': len(scene.vial_ids), 'caps': len(scene.cap_vials),
        'tips': len(scene.tip_ids), 'cap_parking': scene.stations['cap_parking']['slots'],
        'tip_waste': scene.stations['tip_waste']['slots'], 'empty_docks': empty,
    }
    world = initial_world(f'layout-screen-{layout}', compile_protocol(), layout, scene.layout, scene.registry)
    data = scene.new_data(world)
    fk_errors = {side: float(np.linalg.norm(scene.tcp(data, side) - site) / MM) for side, site in scene.homes.items()}
    path = out / layout
    path.mkdir(parents=True, exist_ok=True)
    view = scene.describe()
    (path / 'layout.json').write_text(json.dumps(view, indent=2) + '\n', encoding='utf-8')
    (path / 'top.svg').write_text(top_svg(scene, bounds, points), encoding='utf-8')
    write_csv(path / 'reachability.csv', rows)
    write_csv(path / 'slot_reachability.csv', points)
    if render:
        scene.update_liquids(world)
        with mujoco.Renderer(scene.model, height=760, width=1120) as renderer:
            for camera in ('overview', 'overhead', 'clamp'):
                renderer.update_scene(data, camera=camera)
                (path / f'{camera}.png').write_bytes(png_bytes(renderer.render()))
    if export:
        model = scene.export(path / 'mjcf')
        imported = mujoco.MjModel.from_xml_path(str(model))
        readback = mujoco.MjData(imported)
        mujoco.mj_resetDataKeyframe(imported, readback, imported.key('initial_home').id)
        mujoco.mj_forward(imported, readback)
        pose_error = float(max(np.max(abs(readback.qpos - data.qpos)), np.max(abs(readback.mocap_pos - data.mocap_pos))))
        if pose_error > 1e-8:
            problems.append({'kind': 'mjcf_export_initial_pose_changed', 'difference': pose_error})
    result = {
        'layout_id': layout, 'mounting_screen_passed': not problems, 'mounting_screen_issues': problems,
        'home_fk_error_mm': fk_errors, 'initial_mujoco_contact_count': int(data.ncon),
        'capacity': capacity, 'fixed_station_ik': stations, 'xml_sha256': sha256(scene.xml.encode()).hexdigest(),
        'limits': ['vertical-tool IK approach only', 'nominal mounting envelopes',
                   'whole skill and independent dense swept collision checks remain separate'],
    }
    (path / 'screen.json').write_text(json.dumps(result, indent=2) + '\n', encoding='utf-8')
    return result


def relocation_witness(layout, out, module, initial_dock=None):
    from chemclaw_v03.motion import MotionBackend, MotionRejected

    destinations = {'grid': 'D2', 'services': 'D2', 'split': 'D1'}
    backend = MotionBackend(layout)
    scene = backend.scene
    settings = scene.layout
    if initial_dock is not None:
        other_occupants = {dock for entity, dock in settings['placements'].items() if entity != module}
        if initial_dock in other_occupants or initial_dock not in scene.docks or initial_dock in settings['unavailable_docks']:
            raise ValueError(f'{initial_dock} is unavailable for {module} in {layout}')
        settings = {**settings, 'placements': {**settings['placements'], module: initial_dock}}
    run = f'layout-relocation-{layout}-{module}'
    recipe = compile_protocol()
    initial = initial_world(run, recipe, layout, settings, scene.registry)
    step = {'id': f'{run}-{module}', 'kind': 'relocate_module', 'phase': 'workspace',
            'module_id': module, 'dock_id': destinations[layout]}
    predicted = project_step(initial, step, recipe, settings)
    record = {'run_id': run, 'layout_id': layout, 'step': step,
              'initial_module_dock': initial['modules'][module]['location']['dock_id'],
              'model_xml_sha256': sha256(scene.xml.encode()).hexdigest(), 'initial_world': initial}
    try:
        preflight = backend.preflight(step, initial, predicted)
        receipt = backend.execute(preflight)
        record.update(receipt, status='passed')
    except MotionRejected as error:
        record.update(status='rejected', reason=error.reason, details=error.details)
    path = out / layout / 'relocation.json.gz'
    with gzip.open(path, 'wt', encoding='utf-8') as stream:
        json.dump(record, stream, ensure_ascii=False, allow_nan=False)
    audit = record.get('audit') or record.get('details', {}).get('audit', {})
    return {
        'status': record['status'], 'source': record['initial_module_dock'], 'destination': destinations[layout],
        'receipt': path.relative_to(out).as_posix(), 'reason': record.get('reason'),
        'samples': audit.get('original_samples'), 'dense_samples': audit.get('interpolated_samples'),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--layout', action='append', choices=LAYOUTS, help='Defaults to all candidates')
    parser.add_argument('--no-render', action='store_true')
    parser.add_argument('--export-mjcf', action='store_true')
    parser.add_argument('--verify-relocation', choices=('M03', 'M05'), const='M03', nargs='?',
                        help='Apply and audit the initial work rack or characterization rack reconfiguration per layout')
    parser.add_argument('--initial-dock', help='Test a candidate in a substituted starting Dock for the moving module')
    args = parser.parse_args()
    if args.initial_dock and args.verify_relocation is None:
        parser.error('--initial-dock requires --verify-relocation')
    root = args.out
    root.mkdir(parents=True, exist_ok=True)
    ids = args.layout or LAYOUTS
    results = []
    for layout in ids:
        result = assess(layout, root, render=not args.no_render, export=args.export_mjcf)
        if args.verify_relocation:
            result['relocation_witness'] = relocation_witness(layout, root, args.verify_relocation, args.initial_dock)
            print(layout, 'relocation', result['relocation_witness'], flush=True)
        results.append(result)
    (root / 'comparison.json').write_text(json.dumps(results, indent=2) + '\n', encoding='utf-8')
    for result in results:
        print(result['layout_id'], 'mounting', result['mounting_screen_passed'], 'IK station failures',
              {x['station']: len(x['failed_slots']) for x in result['fixed_station_ik']}, 'issues', result['mounting_screen_issues'])
    success = all(result['mounting_screen_passed'] and result.get('relocation_witness', {}).get('status', 'passed') == 'passed'
                  for result in results)
    return 0 if success else 1


if __name__ == '__main__':
    raise SystemExit(main())
