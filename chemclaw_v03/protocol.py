"""Compile the declared campaign into volumes, material targets and resource-ordered skills."""

from copy import deepcopy
from fractions import Fraction
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
CONFIGS = ROOT / "configs"
DEFAULT_PROTOCOL = CONFIGS / "protocols" / "zif8_screen.json"
DEFAULT_DEVICES = CONFIGS / "device_profiles.json"
STOCKS = {
    "ZN-STOCK": {"volume_uL": 16000, "component": "zn", "concentration_mM": 80},
    "L-STOCK": {"volume_uL": 12000, "component": "ligand", "concentration_mM": 1280},
    "WATER": {"volume_uL": 18000, "component": None, "concentration_mM": 0},
}


class Rejected(ValueError):
    def __init__(self, reason, **details):
        super().__init__(reason)
        self.reason = reason
        self.details = details


def load_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def integer(value, field, minimum=1):
    if type(value) is not int or value < minimum:
        raise Rejected("bad_protocol_field", field=field, minimum=minimum, received=value)
    return value


def exact_ul(value, field):
    if value.denominator != 1 or value < 0:
        raise Rejected("volume_off_integer_uL_grid", field=field, nominal_uL=str(value))
    return value.numerator


def strokes(volume, minimum, maximum):
    """Allocate balanced full-range strokes, including an undersized final remainder."""
    if volume == 0:
        return ()
    count = (volume + maximum - 1) // maximum
    base, remainder = divmod(volume, count)
    if base < minimum:
        raise Rejected("outside_simulated_pump_range", volume_uL=volume, minimum_uL=minimum,
                       maximum_uL=maximum)
    return tuple(base + (i < remainder) for i in range(count))


class Builder:
    def __init__(self, pump):
        self.pump = pump
        self.steps, self.groups = [], []
        self.transfers, self.tip_count = {}, 0

    def start(self, group_id, phase, requires, *, sample_id=None):
        self.group = {"id": group_id, "phase": phase, "requires": list(requires), "step_ids": [],
                      "sample_id": sample_id}
        self.groups.append(self.group)

    def add(self, kind, *, suffix=None, **fields):
        steps = self.group["step_ids"]
        step_id = f"{self.group['id']}-{len(steps) + 1:02d}-{suffix or kind}"
        self.steps.append({"id": step_id, "group_id": self.group["id"], "kind": kind, "phase": self.group["phase"],
                           "depends_on": steps[-1:] or list(self.group["requires"]), **fields})
        steps.append(step_id)
        return step_id

    def vial(self, kind, subject, **fields):
        if kind in {"open_vial", "close_vial"}:
            fields["allow_open_vial_transport"] = True
        return self.add(kind, vial_id=f"V-{subject}", **fields)

    def transfer(self, source, target, volume, *, mix_after=False):
        """One clean tip per draw/dispense pair. A final tip may mix that same receiver."""
        pump = self.pump
        parts = strokes(volume, pump["min_uL"], pump["max_uL"])
        if not parts:
            return
        self.vial("open_vial", source)
        for i, part in enumerate(parts):
            self.tip_count += 1
            tip = f"TIP-{self.tip_count:03d}"
            self.add("attach_tip", tip_id=tip)
            self.vial("aspirate", source, tip_id=tip, volume_uL=part, speed_uL_s=pump["aspirate_uL_s"])
            self.vial("dispense", target, tip_id=tip, volume_uL=part, speed_uL_s=pump["dispense_uL_s"])
            if mix_after and i == len(parts) - 1:
                self.vial("mix", target, tip_id=tip, volume_uL=pump["mix_uL"], cycles=pump["mix_cycles"],
                          speed_uL_s=pump["aspirate_uL_s"])
            self.add("eject_tip", tip_id=tip)
        self.vial("close_vial", source)
        self.transfers[source] = self.transfers.get(source, 0) + volume


def compile_protocol(spec=None, *, profile="full", devices=None):
    """Compute the standard or Gate 2 campaign. Inputs are simulation-only engineering fixtures."""
    spec = deepcopy(spec if spec is not None else load_json(DEFAULT_PROTOCOL))
    if (not isinstance(spec, dict) or spec.get("schema") != "chemclaw.protocol.v2"
            or spec.get("mode") != "simulation" or spec.get("stock_refs") != list(STOCKS)):
        raise Rejected("unsupported_protocol_contract")
    if profile not in {"full", "mini"}:
        raise Rejected("unknown_integration_profile", profile=profile)
    try:
        return _compile(spec, profile, devices if devices is not None else load_json(DEFAULT_DEVICES))
    except (KeyError, TypeError, ZeroDivisionError) as exc:
        raise Rejected("bad_protocol_field", error=str(exc)) from exc


def _compile(spec, profile, devices):
    process, sampling, matrix = (spec[name] for name in ("process", "sampling", "matrix"))
    working = tuple(spec["working_liquids_mM"])
    ratios = tuple(matrix["ligand_to_zinc"])
    if working != (32, 64, 80) or ratios != (8, 12, 16):
        raise Rejected("recipe_matrix_does_not_match_registered_vials", working_mM=working, ligand_to_zinc=ratios)
    order = process["addition_order"]
    if not isinstance(order, list) or len(order) != 3 or set(order) != {"water", "ligand", "zinc_working"}:
        raise Rejected("unsupported_addition_order", received=order)
    if process["transport_during_aging"] not in {"stationary", "sealed_only"}:
        raise Rejected("unsupported_aging_transport_policy")
    if process["open_transport_policy"] != "validated_upright_service_route":
        raise Rejected("unsupported_open_transport_policy")
    if sampling["all_samples"] is not True or sampling["archive_both"] is not True:
        raise Rejected("incomplete_standard_campaign")
    working_total = integer(spec["working_volume_uL"], "working_volume_uL")
    reaction_total = integer(matrix["reaction_volume_uL"], "reaction_volume_uL")
    reagent_ul = integer(matrix["zinc_working_volume_uL"], "zinc_working_volume_uL")
    aliquot = integer(sampling["aliquot_uL"], "aliquot_uL")
    diluent = integer(sampling["diluent_uL"], "diluent_uL")
    aging_s = integer(process["aging_seconds"], "aging_seconds")
    window_s = integer(process["sampling_window_seconds"], "sampling_window_seconds")
    pump = devices["adp1000_sim"]
    if not 0 < pump["min_uL"] <= pump["mix_uL"] <= pump["max_uL"] <= 1000 or pump["mix_cycles"] < 1:
        raise Rejected("invalid_simulated_pump_profile")
    if not (working_total <= 20000 and reaction_total <= 2000 and aliquot + diluent <= 2000):
        raise Rejected("container_capacity_exceeded")
    if reaction_total - aliquot < pump["process_dead_volume_uL"]:
        raise Rejected("insufficient_reaction_volume_for_aliquot")
    if min(reaction_total, working_total, aliquot + diluent) < pump["mix_uL"] + pump["process_dead_volume_uL"]:
        raise Rejected("insufficient_mix_volume")

    builder, targets = Builder(pump), {}
    working_stage = []
    for concentration in working[:1] if profile == "mini" else working:
        work_id = f"W{concentration}"
        stock = exact_ul(Fraction(concentration * working_total, STOCKS["ZN-STOCK"]["concentration_mM"]), work_id)
        water = working_total - stock
        if working_total - 3 * reagent_ul < pump["process_dead_volume_uL"]:
            raise Rejected("insufficient_working_liquid", sample_id=work_id)
        targets[work_id] = {"kind": "working", "volume_uL": working_total, "target_zn_mM": str(concentration),
                            "recipe_uL": {"ZN-STOCK": stock, "WATER": water}}
        builder.start(work_id, "working_liquids", [], sample_id=work_id)
        builder.vial("open_vial", work_id)
        builder.transfer("ZN-STOCK", work_id, stock, mix_after=not water)
        builder.transfer("WATER", work_id, water, mix_after=bool(water))
        working_stage.append(builder.vial("close_vial", work_id))

    reactions = []
    for work_id, target in list(targets.items()):
        zinc = int(target["target_zn_mM"]) * reagent_ul
        for ratio in ratios:
            sample = f"S{len(reactions) + 1:02d}"
            char = sample.replace("S", "C", 1)
            ligand = exact_ul(Fraction(zinc * ratio, STOCKS["L-STOCK"]["concentration_mM"]), sample)
            water = exact_ul(Fraction(reaction_total - reagent_ul - ligand), sample)
            recipes = {"water": ("WATER", water), "ligand": ("L-STOCK", ligand),
                       "zinc_working": (work_id, reagent_ul)}
            transfers = [recipes[component] for component in order if recipes[component][1] > 0]
            targets[sample] = {"kind": "reaction", "volume_uL": reaction_total,
                               "target_zn_mM": str(Fraction(zinc, reaction_total)), "target_ligand_ratio": ratio,
                               "target_ligand_mM": str(Fraction(zinc * ratio, reaction_total)),
                               "recipe_uL": dict(transfers), "working_sample_id": work_id,
                               "aging_seconds": aging_s, "sampling_window_seconds": window_s,
                               "aliquot_uL": aliquot if profile == "full" or sample == "S01" else 0}
            builder.start(sample, "synthesis", working_stage, sample_id=sample)
            builder.vial("open_vial", sample)
            for i, (source, volume) in enumerate(transfers):
                builder.transfer(source, sample, volume, mix_after=i == len(transfers) - 1)
            last = builder.vial("close_vial", sample)
            reactions.append((sample, char, last))

    for sample, char, last in reactions:
        if not targets[sample]["aliquot_uL"]:
            builder.start(f"archive-{sample}", "archive", [last], sample_id=sample)
            builder.vial("archive", sample, sample_id=sample)
            continue
        dilution = Fraction(aliquot + diluent, aliquot)
        targets[char] = {"kind": "characterization", "volume_uL": aliquot + diluent, "parent_id": sample,
                         "target_zn_mM": str(Fraction(targets[sample]["target_zn_mM"]) / dilution),
                         "target_ligand_mM": str(Fraction(targets[sample]["target_ligand_mM"]) / dilution),
                         "target_ligand_ratio": targets[sample]["target_ligand_ratio"],
                         "recipe_uL": {sample: aliquot, "WATER": diluent}, "dilution": str(dilution)}
        builder.start(char, "characterization", [last], sample_id=sample)
        builder.vial("open_vial", char)
        builder.transfer(sample, char, aliquot)
        builder.transfer("WATER", char, diluent, mix_after=True)
        builder.vial("close_vial", char)
        builder.vial("archive", sample, sample_id=sample)
        builder.vial("archive", char, sample_id=char)

    requirement = {"initial_stock_uL": {name: stock["volume_uL"] for name, stock in STOCKS.items()},
                   "stock_uL": {name: builder.transfers.get(name, 0) for name in STOCKS},
                   "tips": builder.tip_count, "tip_reserve": pump["minimum_spare_tips"], "cap_parking": 2,
                   "expected_liquid_waste_uL": 0}
    for name, used in requirement["stock_uL"].items():
        if STOCKS[name]["volume_uL"] - used < pump["stock_dead_volume_uL"]:
            raise Rejected("insufficient_initial_stock", stock_id=name, required_uL=used)
    if (builder.tip_count + pump["minimum_spare_tips"] > pump["clean_tip_capacity"]
            or builder.tip_count > pump["tip_waste_capacity"]):
        raise Rejected("tip_capacity_exceeded", required=builder.tip_count)

    return {"schema": "chemclaw.campaign.plan.v2", "protocol_id": spec["protocol_id"], "profile": profile,
            "mode": "mujoco", "protocol": spec, "steps": builder.steps, "groups": builder.groups,
            "targets": targets, "requirements": requirement, "devices": devices,
            "measurement_status": "not_measured"}
