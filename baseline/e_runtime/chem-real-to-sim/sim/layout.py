"""Photo-based bench layout. Station coordinates are in metres; part dimensions are in mm."""

from dataclasses import dataclass
from pathlib import Path

ASSET_DIR = Path(__file__).resolve().with_name("assets") / "workcell"
# The base envelope and four mounting axes come from 通用底座.STEP.
BASE_WIDTH_MM = 192.0
BASE_DEPTH_MM = 115.0
BASE_HEIGHT_MM = 18.0
BASE_CORNER_MM = 8.0
LOCATOR_CENTERS_MM = tuple((x, y) for x in (-88.0, 88.0) for y in (-49.5, 49.5))
# The mating recess and lead-in match the existing 试管架.STEP.
LOCATOR_DIAMETER_MM = 8.4
LOCATOR_DEPTH_MM = 8.0
LOCATOR_ENTRY_DIAMETER_MM = 10.0
LOCATOR_ENTRY_DEPTH_MM = .8
STOCK_PLATE_HEIGHT_MM = 24.0
STOCK_SEAT_MM = 4.0
SMALL_PLATE_HEIGHT_MM = 14.0
SMALL_SEAT_MM = 5.0


@dataclass(frozen=True)
class Bottle:
    name: str
    body_diameter_mm: float
    mouth_diameter_mm: float
    capped_height_mm: float
    cap_diameter_mm: float
    cap_height_mm: float
    glass_height_mm: float
    shoulder_mm: float
    wall_mm: float
    bottom_mm: float

    @property
    def cap_center_mm(self):
        return self.capped_height_mm - self.cap_height_mm / 2


# Body, mouth and overall dimensions are marked on the product photos.
# Cap envelope, wall, shoulder and uncovered neck height are image estimates.
STOCK_BOTTLE = Bottle("20ml", 27.2, 21.0, 60.0, 29.0, 15.0, 58.0, 44.1, 1.25, 2.2)
SAMPLE_BOTTLE = Bottle("2ml", 11.5, 8.6, 37.0, 13.2, 9.2, 35.1, 27.7, .75, 1.3)
BOTTLES = {"A": STOCK_BOTTLE, "B": STOCK_BOTTLE, "child": SAMPLE_BOTTLE}

STOCK_RACK_CENTER = (.060, -.382)
STOCK_POCKETS_MM = {
    "A": (52, 21),
    "B": (0, -27),
    "spare_left_front": (-52, -27),
    "spare_left_back": (-52, 21),
    "open_front": (52, -27),
    "open_back": (0, 21),
}
MIXING_RACK_CENTER = (-.030, -.253)
MIXING_ACTIVE_SLOT = 7
MIXING_SPARE_SLOTS = (1, 4, 10)
SAMPLE_RACK_CENTERS = ((.273, -.321), (.410, -.321), (.547, -.321))
SAMPLE_POCKETS_MM = tuple((u, v) for u in (-63, -21, 21, 63) for v in (-31, 0, 31))
CAP_SLOT = 5
PRODUCT_SLOT = 2
SAMPLE_RING_RADIUS_MM = 6.12
STOCK_RING_RADIUS_MM = 14.15

WASTE_CENTER = (-.513, -.228)
TIP_BOX_CENTER = (-.380, -.233)
TIP_BOX_OUTER_MM = (118.0, 78.0)
TIP_DECK_Z = .104
TIP_TARGET_Z = TIP_DECK_Z - .036
TIP_GRID_MM = tuple((u, v) for u in (-42, -30, -18, -6, 6, 18, 30, 42) for v in (-25, -15, -5, 5, 15, 25))
TIP_ACTIVE_MM = ((-6, -5), (6, -5))
CLAMP_POINT = (.036, -.155)
CLAMP_SEAT_Z = .030


def stock_slot(name):
    x, y = STOCK_POCKETS_MM[name]
    return STOCK_RACK_CENTER[0] + x * .001, STOCK_RACK_CENTER[1] + y * .001


def mixing_slot(pocket):
    x, y = SAMPLE_POCKETS_MM[pocket]
    u, v = MIXING_RACK_CENTER
    return u + x * .001, v + y * .001


def sample_slot(bank, pocket):
    x, y = SAMPLE_POCKETS_MM[pocket]
    u, v = SAMPLE_RACK_CENTERS[bank]
    # All three right-hand modules sit 90 degrees to the mother-bottle module.
    return u - y * .001, v + x * .001


def slot_floor(kind):
    floor_mm = STOCK_SEAT_MM if kind == "stock" else SMALL_SEAT_MM
    return (BASE_HEIGHT_MM + floor_mm) * .001


def tip_slot(index):
    x, y = TIP_ACTIVE_MM[index]
    return TIP_BOX_CENTER[0] + x * .001, TIP_BOX_CENTER[1] + y * .001
