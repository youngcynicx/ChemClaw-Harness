"""Generate the mm/Z-up prototype Dock and portable carrier STL files."""

import manifold3d as cad
import numpy as np

import layout as lab
from build_layout_meshes import cylinder, rack, write_stl
from harness_standard import ASSETS, CARRIER, DOCK, FOOTPRINT


def slab(height):
    radius = DOCK["corner_radius_mm"]
    return cad.CrossSection.square(tuple(n - 2 * radius for n in FOOTPRINT), center=True).offset(
        radius, cad.JoinType.Round, circular_segments=40
    ).extrude(height)


def bores(height, diameter, locations):
    return cad.Manifold.batch_boolean(
        [cylinder(height + .2, diameter / 2).translate((x, y, -.1)) for x, y in locations], cad.OpType.Add
    )


def make_dock():
    top = DOCK["size_mm"][2]
    dock = slab(top) - bores(top, DOCK["mounting_hole_mm"], lab.LOCATOR_CENTERS_MM)
    radius = DOCK["pin_diameter_mm"] / 2
    chamfer = DOCK["pin_chamfer_mm"]
    insertion = DOCK["pin_height_mm"] - chamfer
    for x, y in DOCK["pin_centers_mm"]:
        shank = cylinder(insertion + .1, radius).translate((x, y, top - .1))
        nose = cad.Manifold.cylinder(chamfer + .04, radius, radius - 1, circular_segments=64).translate(
            (x, y, top + insertion - .04)
        )
        dock = dock + shank + nose
    return dock


def box(part):
    return cad.Manifold.cube(tuple(part["size_mm"]), center=True).translate(tuple(part["center_mm"]))


def make_carrier():
    height = CARRIER["height_mm"]
    body = slab(height)
    depth = CARRIER["socket_depth_mm"]
    (xr, yr), (xs, ys) = DOCK["pin_centers_mm"]
    slot_length, slot_width = CARRIER["slotted_socket_mm"]
    slot_radius = slot_width / 2
    plain_slot = cad.CrossSection.square((slot_length - slot_width, .002), center=True).offset(
        slot_radius, cad.JoinType.Round, circular_segments=64
    )
    relief = plain_slot.extrude(depth + .1).translate((xs, ys, -.1))
    bore = cylinder(depth + .1, CARRIER["round_socket_mm"] / 2).translate((xr, yr, -.1))
    body = body - (relief + bore)
    for x, y in lab.LOCATOR_CENTERS_MM:
        body = body + cylinder(CARRIER["upper_locator_height_mm"] + .08,
                               CARRIER["upper_locator_diameter_mm"] / 2).translate((x, y, height - .08))
    for name in ("tongue", "stem", "grip"):
        body = body + box(CARRIER[name])
    return body


def main():
    ASSETS.mkdir(parents=True, exist_ok=True)
    dock, carrier = make_dock(), make_carrier()
    dock_z = DOCK["size_mm"][2]
    slot_geometry = [(x, y, lab.SAMPLE_RING_RADIUS_MM, lab.SMALL_SEAT_MM) for x, y in lab.SAMPLE_POCKETS_MM]
    bottle_rack = rack(lab.SMALL_PLATE_HEIGHT_MM, slot_geometry)
    errors = {
        "dock/carrier": (dock ^ carrier.translate((0, 0, dock_z))).volume(),
        "carrier/rack": (carrier ^ bottle_rack.translate((0, 0, CARRIER["height_mm"]))).volume(),
    }
    for name, volume in errors.items():
        if volume > .05:
            raise ValueError(f"{name} intersect by {volume:.3f} mm^3 in the seated configuration")
    reversed_volume = (dock ^ carrier.rotate((0, 0, 180)).translate((0, 0, dock_z))).volume()
    if reversed_volume < .05:
        raise ValueError("The pin arrangement must reject reverse seating")
    for name, mesh in (("standard_dock.stl", dock), ("standard_carrier.stl", carrier)):
        write_stl(ASSETS / name, mesh)
        print(f"{name}: {mesh.num_tri()} triangles, {np.round(mesh.bounding_box(), 3)} mm")
    print(f"Seated CAD intersections {errors} mm^3, reversed carrier {reversed_volume:.2f} mm^3")


if __name__ == "__main__":
    main()
