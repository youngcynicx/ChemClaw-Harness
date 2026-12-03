"""Build millimetre STL assets for the ChemClaw vial modules.

Requires numpy and manifold3d. The MuJoCo player uses the exported STLs directly.
"""

import argparse
from math import cos, pi, sin
from pathlib import Path
import struct

import manifold3d as cad
import numpy as np

from layout import (
    ASSET_DIR, BASE_WIDTH_MM, BASE_DEPTH_MM, BASE_CORNER_MM,
    LOCATOR_CENTERS_MM, LOCATOR_DIAMETER_MM, LOCATOR_DEPTH_MM,
    LOCATOR_ENTRY_DIAMETER_MM, LOCATOR_ENTRY_DEPTH_MM,
    STOCK_BOTTLE, SAMPLE_BOTTLE, STOCK_PLATE_HEIGHT_MM, STOCK_SEAT_MM,
    SMALL_PLATE_HEIGHT_MM, SMALL_SEAT_MM, STOCK_POCKETS_MM, SAMPLE_POCKETS_MM,
    STOCK_RING_RADIUS_MM, SAMPLE_RING_RADIUS_MM,
)


def cylinder(height, radius, segments=64):
    return cad.Manifold.cylinder(height, radius, circular_segments=segments)


def rack(height, depths):
    profile = cad.CrossSection.square(
        (BASE_WIDTH_MM - 2 * BASE_CORNER_MM, BASE_DEPTH_MM - 2 * BASE_CORNER_MM), center=True
    ).offset(BASE_CORNER_MM, cad.JoinType.Round, circular_segments=40)
    solid = profile.extrude(height)
    cutters = []
    for x, y, radius, floor in depths:
        cutters.append(cylinder(height - floor + .1, radius).translate((x, y, floor)))
    for x, y in LOCATOR_CENTERS_MM:
        r_bore = LOCATOR_DIAMETER_MM / 2
        r_entry = LOCATOR_ENTRY_DIAMETER_MM / 2
        cutters.append(cylinder(LOCATOR_DEPTH_MM + .1, r_bore).translate((x, y, -.1)))
        cutters.append(cad.Manifold.cylinder(
            LOCATOR_ENTRY_DEPTH_MM + .02, r_entry, r_bore, circular_segments=64
        ).translate((x, y, -.02)))
    model = solid - cad.Manifold.batch_boolean(cutters, cad.OpType.Add)
    check_rack(model, height, depths)
    return model


def check_rack(model, height, depths):
    """Check the four hardware recesses and every vial seat in the solid."""
    for x, y in LOCATOR_CENTERS_MM:
        dowel = cylinder(LOCATOR_DEPTH_MM - .15, LOCATOR_DIAMETER_MM / 2 - .13).translate((x, y, .05))
        if (model ^ dowel).volume() > 1e-4:
            raise ValueError(f"Locator recess obstructed at {(x, y)}")
        cap = model ^ cylinder(.3, 1).translate((x, y, LOCATOR_DEPTH_MM + 1))
        if cap.volume() < .9:
            raise ValueError(f"Locator recess lost its closed end at {(x, y)}")
    for x, y, radius, floor in depths:
        hits = model.ray_cast((x, y, height + 1), (x, y, -1))
        if not hits or abs(height + 1 - hits[0].distance * (height + 2) - floor) > .02:
            raise ValueError(f"Incorrect pocket floor at {(x, y)}")


def bottle(b):
    r = b.body_diameter_mm / 2
    m = b.mouth_diameter_mm / 2
    z = b.glass_height_mm
    s = b.shoulder_mm
    w = b.wall_mm
    heel = .82 if r > 10 else .46
    outline = [
        (0, 0), (r - heel, 0), (r - heel * .26, heel * .35),
        (r, heel * 1.2), (r, s - 1.35), (r - .32, s),
        (m - .32, s + 2.35), (m - .36, z - 3.2),
        (m, z - 2.8), (m, z - 2.1), (m - .30, z - 1.8),
        (m - .24, z - .85), (m, z - .54), (m - .10, z),
        (m - w, z), (m - w, s + 2.6), (r - w, s - .65),
        (r - w, b.bottom_mm + .7), (r - w - .5, b.bottom_mm), (0, b.bottom_mm),
    ]
    return cad.CrossSection([np.array(outline)]).revolve(circular_segments=88)


def cap(b):
    radius = b.cap_diameter_mm / 2
    height = b.cap_height_mm
    teeth = 56 if radius > 10 else 40
    profile = []
    for index in range(teeth):
        for span, depth in ((0, .28), (.18, 0), (.62, 0), (.83, .28)):
            angle = (index + span) * 2 * pi / teeth
            profile.append(((radius - depth) * cos(angle), (radius - depth) * sin(angle)))
    shell = cad.CrossSection([np.array(profile)]).extrude(height - 1.35).translate((0, 0, .67))
    skirt = cylinder(.73, radius)
    top = cylinder(.75, radius - .07).translate((0, 0, height - .75))
    cavity_radius = b.mouth_diameter_mm / 2 + .48
    straight = cylinder(height - .99, cavity_radius).translate((0, 0, -.12))
    cap_bottom = b.capped_height_mm - height
    shoulder_fraction = min(1, max(0, (cap_bottom - .12 - b.shoulder_mm) / 2.35))
    shoulder_span = (b.body_diameter_mm - b.mouth_diameter_mm) / 2
    skirt_inner = b.body_diameter_mm / 2 - .32 - shoulder_fraction * shoulder_span + .36
    flare = cad.Manifold.cylinder(3.2, skirt_inner, cavity_radius, circular_segments=64).translate((0, 0, -.12))
    return ((shell + skirt + top) - (straight + flare)).translate((0, 0, -height / 2))


def check_bottle(spec, glass, lid):
    vertices = glass.to_mesh().vert_properties[:, :3]
    diameter = float(np.max(vertices[:, 0]) - np.min(vertices[:, 0]))
    neck = vertices[vertices[:, 2] > spec.shoulder_mm + 2.35]
    neck_diameter = float(2 * np.max(np.linalg.norm(neck[:, :2], axis=1)))
    capped_height = lid.bounding_box()[5] + spec.cap_center_mm
    for measured, expected in (
        (diameter, spec.body_diameter_mm),
        (neck_diameter, spec.mouth_diameter_mm),
        (capped_height, spec.capped_height_mm),
    ):
        if abs(measured - expected) > .02:
            raise ValueError(f"{spec.name}: {measured} mm does not match {expected} mm")
    mounted_lid = lid.translate((0, 0, spec.cap_center_mm))
    penetration = (mounted_lid ^ glass).volume()
    if penetration > .05:
        raise ValueError(f"{spec.name}: cap and glass overlap by {penetration:.3f} mm3")


def write_stl(path, solid):
    if solid.status() != cad.Error.NoError or solid.volume() <= 0:
        raise ValueError(f"Invalid CAD solid for {path.name}: {solid.status()}")
    mesh = solid.to_mesh()
    points = mesh.vert_properties[:, :3][mesh.tri_verts]
    normals = np.cross(points[:, 1] - points[:, 0], points[:, 2] - points[:, 0])
    normals /= np.linalg.norm(normals, axis=1)[:, None]
    facets = np.empty(len(points), dtype=[
        ("normal", "<f4", 3), ("vertices", "<f4", (3, 3)), ("flag", "<u2"),
    ])
    facets["normal"] = normals
    facets["vertices"] = points
    facets["flag"] = 0
    path.write_bytes(b"ChemClaw, millimetres, Z up".ljust(80, b" ") + struct.pack("<I", len(facets)) + facets.tobytes())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ASSET_DIR)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    mothers = [(x, y, STOCK_RING_RADIUS_MM, STOCK_SEAT_MM) for x, y in STOCK_POCKETS_MM.values()]
    samples = [(x, y, SAMPLE_RING_RADIUS_MM, SMALL_SEAT_MM) for x, y in SAMPLE_POCKETS_MM]
    solids = {
        "rack_20ml.stl": rack(STOCK_PLATE_HEIGHT_MM, mothers),
        "rack_2ml.stl": rack(SMALL_PLATE_HEIGHT_MM, samples),
    }
    for spec in (STOCK_BOTTLE, SAMPLE_BOTTLE):
        glass = bottle(spec)
        lid = cap(spec)
        check_bottle(spec, glass, lid)
        solids[f"glass_{spec.name}.stl"] = glass
        solids[f"cap_{spec.name}.stl"] = lid
    for name, solid in solids.items():
        write_stl(args.output / name, solid)
        print(name, "triangles", solid.num_tri(), "volume mm3", round(solid.volume(), 2))


if __name__ == "__main__":
    main()
