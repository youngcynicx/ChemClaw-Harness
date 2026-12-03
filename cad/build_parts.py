"""Build millimetre-scale closed CAD meshes from the v0.3 source parameters."""

import argparse
import csv
import json
from pathlib import Path
import sys

import manifold3d as cad

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'baseline/e_runtime/chem-real-to-sim/sim'))

from build_layout_meshes import write_stl  # noqa: E402
from chemclaw_v03.configs import load_layout, load_registry  # noqa: E402


def box(size, centre):
    return cad.Manifold.cube(tuple(size), center=True).translate(centre)


def union(parts):
    return cad.Manifold.batch_boolean(parts, cad.OpType.Add)


def pattern(config, standard):
    size = config['plate_size_mm']
    top = float(size[2])
    inner = config['bore_radius_mm']
    height = config['collar_height_mm']
    wall = 1.4
    deck = box(size, (0, 0, top / 2))
    locators = standard['carrier']['upper_locator_diameter_mm']
    bore = (locators + .4) / 2
    cutters = [cad.Manifold.cylinder(top + .2, bore, circular_segments=48).translate((x, y, -.10))
               for x in (-88, 88) for y in (-49.5, 49.5)]
    collars = []
    for x, y, floor in config['slots_mm'].values():
        if abs(floor - standard['carrier']['height_mm'] - top) > 1e-9:
            raise ValueError('Configured pocket floor disagrees with insert stack')
        span = 2 * (inner + wall)
        collar = box((span, span, height + .05), (x, y, top + height / 2 - .025))
        hole = box((2 * inner, 2 * inner, height + .20), (x, y, top + height / 2))
        collars.append(collar - hole)
    return (deck - union(cutters)) + union(collars)


def basin(config):
    wx, wy, height = config['size_mm']
    top = config['xyz_mm'][2]
    border = 2
    body = box((wx, wy, height), (0, 0, height / 2))
    removal = box((wx - 2 * border, wy - 2 * border, height - top + .10),
                  (0, 0, (height + top + .10) / 2))
    return body - removal


def stations(layout):
    inputs = layout['stations']
    clamp = inputs['clamp']
    base_height = clamp['xyz_mm'][2]
    housing = base_height - 2
    body = box((100, 61, housing), (-40, 0, housing / 2))
    support = cad.Manifold.cylinder(base_height, 15, circular_segments=48)
    carriage = box((50, 5, 6), (-22, 0, -9))
    pad = box((6, 6, 8), (0, 0, 0))
    beam = box((6, 5, 12), (0, 0, -4))
    cap = inputs['cap_parking']
    size = cap['size_mm']
    return {
        'clamp_mount': body + support,
        'clamp_pad': carriage + pad + beam,
        'cap_parking': box(size, (0, 0, size[2] / 2)),
        'tip_rack': basin(inputs['tip_rack']),
        'tip_waste': basin(inputs['tip_waste']),
        'liquid_waste': basin(inputs['liquid_waste']),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    out = args.out
    out.mkdir(parents=True, exist_ok=True)
    registry = load_registry()
    source = ROOT / 'baseline/e_runtime/chem-real-to-sim/sim/standard_dock.json'
    standard = json.loads(source.read_text(encoding='utf-8'))
    models = {name: pattern(cfg, standard) for name, cfg in registry['patterns'].items()}
    models.update(stations(load_layout('grid')))
    with (out / 'CAD_DIMENSIONS.csv').open('w', encoding='utf-8', newline='') as stream:
        writer = csv.writer(stream)
        writer.writerow(('part', 'min_x_mm', 'min_y_mm', 'min_z_mm', 'max_x_mm', 'max_y_mm', 'max_z_mm', 'volume_mm3', 'status'))
        for name, model in models.items():
            write_stl(out / f'{name}.stl', model)
            writer.writerow([name, *[f'{n:.4f}' for n in model.bounding_box()], f'{model.volume():.4f}', 'simulation_prototype'])
    print(f'{len(models)} validated CAD meshes in {out}')


if __name__ == '__main__':
    main()
