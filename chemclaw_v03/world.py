"""Campaign world, exclusive locations and exactly conserved nominal liquid accounts."""

from copy import deepcopy
from fractions import Fraction
import math

from .protocol import CONFIGS, STOCKS, Rejected, integer, load_json


def liquid(volume=0, *, amounts=None, sources=None):
    return {"volume_uL": volume, "amounts_nmol": amounts or {}, "source_uL": sources or {}}


def combine(first, second, factor=1):
    result = liquid(first["volume_uL"] + factor * second["volume_uL"])
    for key in ("amounts_nmol", "source_uL"):
        before, moved = first[key], second[key]
        for name in sorted(before.keys() | moved.keys()):
            quantity = Fraction(before.get(name, "0")) + factor * Fraction(moved.get(name, "0"))
            if quantity < 0:
                raise Rejected("negative_liquid_account", component=name, amount=str(quantity))
            if quantity:
                result[key][name] = str(quantity)
    return result


def portion(account, volume):
    if not 0 < volume <= account["volume_uL"]:
        raise Rejected("source_volume_below_transfer", volume_uL=volume, available_uL=account["volume_uL"])
    ratio = Fraction(volume, account["volume_uL"])
    return liquid(volume, amounts={name: str(Fraction(value) * ratio) for name, value in account["amounts_nmol"].items()},
                  sources={name: str(Fraction(value) * ratio) for name, value in account["source_uL"].items()})


def total(world):
    accounts = [vial["liquid"] for vial in world["vials"].values()]
    accounts += [world["inventory"]["tip_liquid"], world["inventory"]["liquid_waste"]]
    result = liquid()
    for account in accounts:
        result = combine(result, account)
    return result


def station(station_id, slot_id):
    return {"kind": "station", "station_id": station_id, "slot_id": str(slot_id)}


def dock(dock_id):
    return {"kind": "dock", "dock_id": dock_id}


def layouts():
    return sorted(path.stem for path in (CONFIGS / "layouts").glob("*.json"))


def load_layout(layout_id):
    if layout_id not in layouts():
        raise Rejected("unknown_layout", layout_id=layout_id)
    from .configs import load_layout as expanded_layout
    return expanded_layout(layout_id)


def physical_registry():
    return load_json(CONFIGS / "module_registry.json")


def initial_world(run_id, plan, layout_id, layout, registry):
    pump = plan["devices"]["adp1000_sim"]
    modules, vials, caps, samples = {}, {}, {}, {}
    for module_id, entry in registry["modules"].items():
        dock_id = layout["placements"][module_id]
        if dock_id not in layout["docks"]:
            raise Rejected("unregistered_initial_dock", dock_id=dock_id, module_id=module_id)
        slots = registry["patterns"][entry["pattern"]]["slots_mm"]
        if len(entry["vials"]) > len(slots):
            raise Rejected("rack_capacity_exceeded", module_id=module_id)
        modules[module_id] = {"module_id": module_id, "spec_id": entry["pattern"], "pattern": entry["pattern"],
                              "location": dock(dock_id), "position_evidence": "planned", "version": 0}
        for index, vial_id in enumerate(entry["vials"], 1):
            if not vial_id:
                continue
            if vial_id in vials or str(index) not in slots:
                raise Rejected("duplicate_or_missing_vial_slot", vial_id=vial_id, module_id=module_id)
            subject = vial_id.removeprefix("V-")
            cap_id = f"CAP-{subject}"
            stock, target = STOCKS.get(subject), plan["targets"].get(subject)
            account = liquid()
            if stock:
                volume = stock["volume_uL"]
                amounts = {stock["component"]: str(stock["concentration_mM"] * volume)} if stock["component"] else {}
                account = liquid(volume, amounts=amounts, sources={subject: str(volume)})
            size = entry["spec_id"]
            if size not in {"20ml", "2ml"}:
                raise Rejected("unknown_vial_capacity", spec_id=size)
            location = {"kind": "slot", "module_id": module_id, "slot_id": str(index)}
            vials[vial_id] = {"vial_id": vial_id, "spec_id": size, "cap_id": cap_id,
                              "sample_id": subject if target else None, "stock_id": subject if stock else None,
                              "capacity_uL": registry["vial_specs"][size]["capacity_uL"],
                              "location": location, "position_evidence": "planned", "liquid": account, "version": 0}
            caps[cap_id] = {"cap_id": cap_id, "vial_id": vial_id, "location": {"kind": "vial", "vial_id": vial_id}}
            if target:
                samples[subject] = {"sample_id": subject, "vial_id": vial_id, "target": target,
                                    "parent_id": target.get("parent_id"), "working_sample_id": target.get("working_sample_id"),
                                    "process_state": "registered", "reaction_started_s": None, "sampled_at_s": None,
                                    "ready_at_s": None, "deadline_s": None, "measurement_status": "not_measured",
                                    "measurements": {"phase_identity": None, "particle_size": None, "yield": None},
                                    "mixed": False, "last_event_seq": None}
    missing = (set(STOCKS) | set(plan["targets"])) - {vial.removeprefix("V-") for vial in vials}
    if missing:
        raise Rejected("undeclared_required_vials", missing=sorted(missing))
    if len({entry["location"]["dock_id"] for entry in modules.values()}) != len(modules):
        raise Rejected("duplicate_module_placement")
    tips = {f"TIP-{slot:03d}": {"location": station("tip_rack", slot), "state": "clean", "batch_id": "SIM-TIPS"}
            for slot in range(1, pump["clean_tip_capacity"] + 1)}
    world = {"schema": "chemclaw.campaign.world.v2", "mode": "mujoco", "run_id": run_id, "layout_id": layout_id,
             "protocol_id": plan["protocol_id"], "profile": plan["profile"], "world_revision": 0, "last_event_seq": 0,
             "sim_time_s": 0.0, "status": "queued", "phase": None, "current_step": None, "done": [],
             "modules": modules, "vials": vials, "caps": caps, "tips": tips, "samples": samples,
             "device": {"tip_id": None, "tip_source_id": None, "tip_contact_id": None,
                        "held_by_arm": {"L": None, "R": None}},
             "inventory": {"tip_liquid": liquid(), "liquid_waste": liquid(), "tips_used": 0,
                           "tips_available": len(tips), "tip_waste_capacity": pump["tip_waste_capacity"]},
             "motion_checkpoint": None, "last_error": None}
    world["initial_liquid"] = total(world)
    refresh_progress(world, plan)
    return world


def refresh_progress(world, plan):
    finished = set(world["done"])
    all_steps = {step["id"] for step in plan["steps"]}
    world["progress"] = {"completed_steps": len(finished & all_steps), "total_steps": len(all_steps),
                         "relocations": len(finished - all_steps),
                         "work_completed": sum(sample["process_state"] == "prepared_sim"
                                               for sample in world["samples"].values() if sample["target"]["kind"] == "working"),
                         "samples_archived": sum(sample["process_state"] == "prepared_and_archived_sim"
                                                 for sample in world["samples"].values()),
                         "samples_total": sum(sample["target"]["kind"] != "working" for sample in world["samples"].values())}


def cap_closed(world, vial_id):
    vial = world["vials"][vial_id]
    cap = world["caps"][vial["cap_id"]]
    return cap["vial_id"] == vial_id and cap["location"] == {"kind": "vial", "vial_id": vial_id}


def vial_location(world, vial_id):
    where = world["vials"][vial_id]["location"]
    if where["kind"] == "slot":
        return {**world["modules"][where["module_id"]]["location"], **where}
    return dict(where)


def pass_time(world, seconds):
    if not math.isfinite(seconds) or seconds < world["sim_time_s"]:
        raise Rejected("simulation_time_regression", seconds=seconds)
    world["sim_time_s"] = seconds


def assert_window(sample, now):
    ready, deadline = sample["ready_at_s"], sample["deadline_s"]
    if ready is None or now < ready:
        raise Rejected("aging_time_not_met", sample_id=sample["sample_id"], ready_at_s=ready, sim_time_s=now)
    if now > deadline:
        raise Rejected("sampling_window_missed", sample_id=sample["sample_id"], deadline_s=deadline, sim_time_s=now)


def own_tip(world, tip_id):
    tip = world["tips"].get(tip_id)
    if (not tip or world["device"]["tip_id"] != tip_id or tip["state"] != "attached"
            or tip["location"] != {"kind": "attached", "arm": "L"}):
        raise Rejected("tip_not_attached", tip_id=tip_id)
    return tip


def open_slot(world, capacity):
    used = {cap["location"].get("slot_id") for cap in world["caps"].values()
            if cap["location"].get("station_id") == "cap_parking"}
    for i in range(1, capacity + 1):
        if str(i) not in used:
            return str(i)
    raise Rejected("cap_parking_full", capacity=capacity)


def set_cap(world, step, layout):
    vial_id = step["vial_id"]
    vial = world["vials"][vial_id]
    if vial["location"]["kind"] != "slot" or any(entry["location"].get("station_id") == "clamp"
                                                  for entry in world["vials"].values()):
        raise Rejected("clamp_or_vial_location_unavailable", vial_id=vial_id)
    cap = world["caps"][vial["cap_id"]]
    if cap["vial_id"] != vial_id:
        raise Rejected("wrong_cap_identity", vial_id=vial_id, cap_id=vial["cap_id"])
    sample = world["samples"].get(vial["sample_id"])
    if step["kind"] == "open_vial":
        if not cap_closed(world, vial_id):
            raise Rejected("vial_not_confirmed_closed", vial_id=vial_id)
        parking = layout["stations"]["cap_parking"]
        capacity = parking.get("slots", parking.get("capacity", parking.get("rows", 0) * parking.get("cols", 0)))
        cap["location"] = station("cap_parking", open_slot(world, capacity))
        if sample and sample["target"]["kind"] == "reaction" and sample["process_state"] == "aging":
            assert_window(sample, world["sim_time_s"])
            sample["process_state"] = "ready_for_sampling"
        elif sample and sample["process_state"] == "registered":
            sample["process_state"] = "preparing"
    else:
        if cap["location"].get("station_id") != "cap_parking":
            raise Rejected("original_cap_not_parked", vial_id=vial_id)
        cap["location"] = {"kind": "vial", "vial_id": vial_id}
        if sample and sample["mixed"]:
            if sample["target"]["kind"] == "working":
                sample["process_state"] = "prepared_sim"
            elif sample["target"]["kind"] == "reaction" and sample["sampled_at_s"] is None:
                sample["process_state"] = "aging"
            elif sample["target"]["kind"] == "characterization":
                sample["process_state"] = "capped"
    vial["version"] += 1


def transfer(world, step, pump):
    vial_id, tip_id, kind = step["vial_id"], step["tip_id"], step["kind"]
    own_tip(world, tip_id)
    vial = world["vials"][vial_id]
    cap = world["caps"][vial["cap_id"]]
    if cap["location"].get("station_id") != "cap_parking" or cap["vial_id"] != vial_id:
        raise Rejected("vial_not_confirmed_open", vial_id=vial_id)
    volume = integer(step["volume_uL"], "volume_uL")
    if not pump["min_uL"] <= volume <= pump["max_uL"]:
        raise Rejected("outside_simulated_pump_range", volume_uL=volume)
    device, inventory = world["device"], world["inventory"]
    bottle, tip = vial["liquid"], inventory["tip_liquid"]
    sample = world["samples"].get(vial["sample_id"])
    dead = pump["stock_dead_volume_uL" if vial["stock_id"] else "process_dead_volume_uL"]
    if kind == "aspirate":
        if bottle["volume_uL"] - volume < dead:
            raise Rejected("insufficient_liquid_above_dead_volume", vial_id=vial_id, volume_uL=volume, dead_volume_uL=dead)
        if device["tip_contact_id"] is not None or device["tip_source_id"] not in {None, vial_id}:
            raise Rejected("tip_contamination_guard", tip_id=tip_id, vial_id=vial_id)
        if tip["volume_uL"] + volume > pump["max_uL"]:
            raise Rejected("pipette_capacity_exceeded", tip_id=tip_id)
        if sample and sample["target"]["kind"] == "reaction":
            assert_window(sample, world["sim_time_s"])
            if sample["sampled_at_s"] is not None:
                raise Rejected("aliquot_already_withdrawn", sample_id=sample["sample_id"])
            sample["sampled_at_s"] = world["sim_time_s"]
            sample["process_state"] = "sampled"
        moved = portion(bottle, volume)
        vial["liquid"], inventory["tip_liquid"] = combine(bottle, moved, -1), combine(tip, moved)
        device["tip_source_id"] = vial_id
    elif kind == "dispense":
        if bottle["volume_uL"] + volume > vial["capacity_uL"]:
            raise Rejected("container_capacity_exceeded", vial_id=vial_id, volume_uL=volume)
        moved = portion(tip, volume)
        vial["liquid"], inventory["tip_liquid"] = combine(bottle, moved), combine(tip, moved, -1)
        device["tip_contact_id"] = vial_id
        if sample and sample["target"]["kind"] == "reaction" and sample["reaction_started_s"] is None:
            if {"zn", "ligand"} <= vial["liquid"]["amounts_nmol"].keys():
                sample["reaction_started_s"] = world["sim_time_s"]
                sample["ready_at_s"] = world["sim_time_s"] + sample["target"]["aging_seconds"]
                sample["deadline_s"] = sample["ready_at_s"] + sample["target"]["sampling_window_seconds"]
    else:
        if not sample or tip["volume_uL"] or bottle["volume_uL"] - volume < dead:
            raise Rejected("mix_outside_valid_simulated_volume", vial_id=vial_id)
        if device["tip_contact_id"] not in {None, vial_id}:
            raise Rejected("tip_contamination_guard", tip_id=tip_id, vial_id=vial_id)
        integer(step["cycles"], "mix_cycles")
        sample["mixed"] = True
        sample["process_state"] = "mixed"
        device["tip_contact_id"] = vial_id
    vial["version"] += 1


def change_tip(world, step, pump):
    tip_id = step["tip_id"]
    tip = world["tips"].get(tip_id)
    inventory, device = world["inventory"], world["device"]
    if step["kind"] == "attach_tip":
        if device["tip_id"] or not tip or tip["state"] != "clean" or tip["location"].get("station_id") != "tip_rack":
            raise Rejected("clean_tip_unavailable", tip_id=tip_id)
        if inventory["tips_used"] >= pump["tip_waste_capacity"]:
            raise Rejected("tip_waste_full")
        device["tip_id"] = tip_id
        inventory["tips_available"] -= 1
        tip.update(state="attached", location={"kind": "attached", "arm": "L"})
    else:
        own_tip(world, tip_id)
        if inventory["tips_used"] >= pump["tip_waste_capacity"]:
            raise Rejected("tip_waste_full")
        tip_account = inventory["tip_liquid"]
        if tip_account["volume_uL"]:
            if not step.get("discard_residual"):
                raise Rejected("tip_contains_liquid", tip_id=tip_id, volume_uL=tip_account["volume_uL"])
            waste = combine(inventory["liquid_waste"], tip_account)
            if waste["volume_uL"] > pump["liquid_waste_capacity_uL"]:
                raise Rejected("liquid_waste_full")
            inventory["liquid_waste"], inventory["tip_liquid"] = waste, liquid()
        inventory["tips_used"] += 1
        tip.update(state="discarded", location=station("tip_waste", inventory["tips_used"]))
        device.update(tip_id=None, tip_contact_id=None, tip_source_id=None)


def move_module(world, step, plan, layout):
    module_id, target = step["module_id"], step["dock_id"]
    module = world["modules"][module_id]
    if target not in layout["docks"] or target in layout.get("unavailable_docks", []):
        raise Rejected("unavailable_destination_dock", dock_id=target)
    if any(other["location"] == dock(target) for other in world["modules"].values()):
        raise Rejected("occupied_destination_dock", dock_id=target)
    if module["location"]["kind"] != "dock" or world["device"]["held_by_arm"]["R"] is not None:
        raise Rejected("module_or_arm_position_unknown", module_id=module_id)
    for vial_id, vial in world["vials"].items():
        if vial["location"].get("module_id") != module_id:
            continue
        if not cap_closed(world, vial_id):
            raise Rejected("open_module_payload", module_id=module_id, vial_id=vial_id)
        sample = world["samples"].get(vial["sample_id"])
        if (sample and sample["process_state"] == "aging" and world["sim_time_s"] < sample["ready_at_s"]
                and plan["protocol"]["process"]["transport_during_aging"] != "sealed_only"):
            raise Rejected("stationary_aging_guard", sample_id=sample["sample_id"], module_id=module_id)
    module.update(location=dock(target), version=module["version"] + 1, position_evidence="planned")


def archive_vial(world, step):
    vial_id, sample_id = step["vial_id"], step["sample_id"]
    vial, sample = world["vials"][vial_id], world["samples"][sample_id]
    target = sample["target"]
    expected_ul = target["volume_uL"] - target.get("aliquot_uL", 0)
    if (vial["sample_id"] != sample_id or not cap_closed(world, vial_id) or not sample["mixed"]
            or vial["location"]["kind"] != "slot" or vial["liquid"]["volume_uL"] != expected_ul):
        raise Rejected("sample_not_ready_to_archive", sample_id=sample_id, expected_uL=expected_ul)
    if target["kind"] == "reaction":
        if target["aliquot_uL"] and sample["sampled_at_s"] is None:
            raise Rejected("required_aliquot_missing", sample_id=sample_id)
        if world["sim_time_s"] < sample["ready_at_s"]:
            raise Rejected("aging_time_not_met", sample_id=sample_id)
    sample["process_state"] = "prepared_and_archived_sim"


def project_step(before, step, plan, layout, *, duration_s=0.0):
    """A prediction only. No mutation of inputs or claiming physical evidence."""
    if step["id"] in before["done"]:
        raise Rejected("step_already_committed", step_id=step["id"])
    missing = set(step.get("depends_on", ())) - set(before["done"])
    if missing:
        raise Rejected("prerequisites_not_committed", step_id=step["id"], dependencies=sorted(missing))
    world = deepcopy(before)
    pass_time(world, before["sim_time_s"] + duration_s)
    pump = plan["devices"]["adp1000_sim"]
    kind = step["kind"]
    if kind in {"open_vial", "close_vial"}:
        set_cap(world, step, layout)
    elif kind in {"aspirate", "dispense", "mix"}:
        transfer(world, step, pump)
    elif kind in {"attach_tip", "eject_tip"}:
        change_tip(world, step, pump)
    elif kind == "relocate_module":
        move_module(world, step, plan, layout)
    elif kind == "archive":
        archive_vial(world, step)
    else:
        raise Rejected("unknown_skill", kind=kind)
    world["phase"] = step["phase"]
    world["done"].append(step["id"])
    world["world_revision"] += 1
    refresh_progress(world, plan)
    return world


def verify_world(world, plan):
    """Independent final accounting, identity and conservation checks."""
    vial_slots = [tuple(sorted(vial["location"].items())) for vial in world["vials"].values()]
    used_docks = [module["location"].get("dock_id") for module in world["modules"].values()]
    cap_locations = [tuple(sorted(cap["location"].items())) for cap in world["caps"].values()]
    checks = {"conserved": total(world) == world["initial_liquid"], "caps_closed": all(cap_closed(world, v) for v in world["vials"]),
              "unique_locations": len(set(vial_slots)) == len(vial_slots) and len(set(used_docks)) == len(used_docks)
              and len(set(cap_locations)) == len(cap_locations), "tip_empty": world["device"]["tip_id"] is None
              and world["inventory"]["tip_liquid"]["volume_uL"] == 0,
              "no_liquid_waste_in_fixture": world["inventory"]["liquid_waste"]["volume_uL"] == 0,
              "tip_count_matches": world["inventory"]["tips_used"] == plan["requirements"]["tips"],
              "steps_committed_once": len(set(world["done"])) == len(world["done"])
              and set(step["id"] for step in plan["steps"]) <= set(world["done"]),
              "stock_matches": all(world["vials"][f"V-{stock}"]["liquid"]["volume_uL"]
                                   == STOCKS[stock]["volume_uL"] - used
                                   for stock, used in plan["requirements"]["stock_uL"].items())}
    samples = {}
    for sample_id, sample in world["samples"].items():
        target = sample["target"]
        vial = world["vials"][sample["vial_id"]]
        account = vial["liquid"]
        used = sum(item["recipe_uL"].get(sample_id, 0) for item in plan["targets"].values())
        vol = target["volume_uL"] - used
        amounts = account["amounts_nmol"]
        checks_here = {"volume": account["volume_uL"] == vol, "zn": Fraction(amounts.get("zn", "0"))
                       == Fraction(target["target_zn_mM"]) * vol,
                       "ligand": Fraction(amounts.get("ligand", "0")) == Fraction(target.get("target_ligand_mM", "0")) * vol,
                       "state": sample["process_state"] == ("prepared_sim" if target["kind"] == "working"
                                                           else "prepared_and_archived_sim"),
                       "lineage": sum((Fraction(value) for value in account["source_uL"].values()), Fraction(0)) == vol,
                       "measurement_status": sample["measurement_status"] == "not_measured"}
        if target.get("aliquot_uL"):
            time = sample["sampled_at_s"]
            checks_here["aging"] = time is not None and sample["ready_at_s"] <= time <= sample["deadline_s"]
        samples[sample_id] = checks_here
    return {"passed": all(checks.values()) and all(all(check.values()) for check in samples.values()),
            "checks": checks, "samples": samples, "liquid": total(world)}


def passports(world):
    rows = []
    for sample_id, sample in world["samples"].items():
        vial = world["vials"][sample["vial_id"]]
        location = vial_location(world, sample["vial_id"])
        amount, target = vial["liquid"], sample["target"]
        rows.append({**sample, **location, "location": location, "container_id": sample["vial_id"], "cap_id": vial["cap_id"],
                     "cap_state": "closed_sim" if cap_closed(world, sample["vial_id"]) else "open_sim",
                     "position_evidence": vial["position_evidence"], "target_zn_mM": target["target_zn_mM"],
                     "target_ligand_ratio": target.get("target_ligand_ratio"), "dilution": target.get("dilution"),
                     "nominal_volume_uL": amount["volume_uL"], "liquid": amount,
                     "nominal_zn_mM": str(Fraction(amount["amounts_nmol"].get("zn", "0")) / amount["volume_uL"])
                     if amount["volume_uL"] else None})
    return rows
