"""Read capabilities from the frozen deterministic registries."""

from collections import Counter
from functools import lru_cache

from chemclaw_v032.configs import CONFIG, ToolSpec, tip_locations
from chemclaw_v032.protocol import STOCKS, load_json, registered_protocols
from chemclaw_v032.runtime import EVENT_BY_SKILL, compile_campaign
from chemclaw_v032.world import load_layout, physical_registry


REFERENCE_GROUP = load_json(CONFIG / "campaign_groups" / "cross_material_v041.json")
SHARED_LAYOUT = REFERENCE_GROUP["layout_id"]
REFERENCE_SEQUENCE = tuple((stage["protocol_id"], stage["profile"]) for stage in REFERENCE_GROUP["runs"])
SUPPORTED_LAYOUTS = ("grid", "stober_v041", "stober_v041_rear", SHARED_LAYOUT)


def selector(protocol_id, profile, max_batch_size=3):
    request = {"protocol_id": protocol_id, "profile": profile, "strategy": "B2", "max_batch_size": max_batch_size}
    if protocol_id == "zif8_screen_v1" and profile == "full":
        request["reaction_aware"] = True
    if protocol_id == "stober_screen_v1" and profile == "mini":
        request["layout_id"] = "stober_v041_rear"
    return request


@lru_cache(maxsize=1)
def query_protocols():
    protocols = {}
    for pid, definition in registered_protocols().items():
        variants = {}
        for profile in ("full", "mini"):
            plan, layout, world = compile_campaign(selector(pid, profile))
            variants[profile] = {"archived_samples": world["progress"]["samples_total"],
                                 "preparation_samples": len(plan["targets"]) - world["progress"]["samples_total"],
                                 "layout": layout["layout_id"], "requirements": plan["requirements"],
                                 "process_constraints": plan["protocol"].get("process", {}),
                                 "sample_kinds": dict(Counter(t.get("kind", "registered") for t in plan["targets"].values()))}
        protocols[pid] = {"material": definition["material"], "profiles": variants,
                          "parameters": {"max_batch_size": [2, 3]}, "recipe": "frozen"}
    return protocols


def observe_workspace(layout_id):
    layout = load_layout(layout_id)
    registry = physical_registry(layout)
    tool = ToolSpec(**registry["tip"])
    return {"layout_id": layout["layout_id"], "docks": layout["docks"],
            "unavailable_docks": layout["unavailable_docks"], "initial_placements": layout["placements"],
            "modules": registry["modules"], "container_specs": registry["vial_specs"],
            "dock_interface": registry["dock_interface"], "stations": sorted(layout["stations"]),
            "tool": {"spec_id": tool.spec_id, "length_mm": tool.length_mm},
            "tip_slots": {kind: len(tip_locations(layout, kind)) for kind in ("clean", "waste")},
            "reagent_pools": registry.get("reagent_pools", {}),
            "evidence": "registered_simulation_configuration"}


def query_inventory(layout_id):
    layout = load_layout(layout_id)
    registry = physical_registry(layout)
    expected = {}
    # Only include stock placed by a registered protocol in this layout family.
    families = layout.get("protocol_families", [layout.get("layout_family", "legacy")])
    for pid, cfg in registered_protocols().items():
        if cfg["layout_family"] not in families:
            continue
        _, _, world = compile_campaign({**selector(pid, "mini"), "layout_id": layout_id})
        expected.update({vial["stock_id"]: {"vial_id": vial_id, "initial_uL": vial["liquid"]["volume_uL"]}
                         for vial_id, vial in world["vials"].items() if vial["stock_id"]})
    return {"layout_id": layout_id, "stock": expected, "reagent_pool_ids": sorted(registry.get("reagent_pools", {})),
            "tip_slots": {kind: len(tip_locations(layout, kind)) for kind in ("clean", "waste")},
            "cap_parking_slots": registry["cap_parking_count"], "evidence": "compiled_initial_simulation_state"}


def query_devices():
    fixtures = load_json(CONFIG / "process_devices.json")
    layouts = {}
    for layout_id in SUPPORTED_LAYOUTS:
        layout = load_layout(layout_id)
        layouts[layout_id] = {key: value for key, value in layout["stations"].items() if "device_spec_id" in value}
    return {"arms": {"left": {"model": "FR3", "tool": "adp1000_sim", "tip_length_mm": 68},
                     "right": {"model": "FR3", "tools": ["vial/module gripper", "cap handling"]}},
            "instrument_profiles": {"adp1000_sim": load_json(CONFIG / "device_profiles.json")["adp1000_sim"], **fixtures},
            "layout_device_stations": layouts}


@lru_cache(maxsize=1)
def query_capabilities():
    return {"schema": "chemclaw.agent.capabilities.v1", "release_base": "v0.4.1b", "mode": "mujoco_offline",
            "protocols": query_protocols(), "reagents": {**STOCKS, **load_json(CONFIG / "reagents.json")},
            "workspace": {key: observe_workspace(key) for key in SUPPORTED_LAYOUTS},
            "inventory": {key: query_inventory(key) for key in SUPPORTED_LAYOUTS}, "devices": query_devices(),
            "skills": sorted(EVENT_BY_SKILL), "campaigns": {"shared_layout": SHARED_LAYOUT,
                "two_stage": "one registered profile of each material in requested order, subject to preflight",
                "three_stage_reference": REFERENCE_SEQUENCE, "continuous_world": True},
            "controls": {"fixed_motion_policy": "continuous", "default_strategy": "B2", "recipe_edits": False,
                         "runtime_layout_selection": "deterministic Workspace Compiler"},
            "artifacts": {"independent_audit": True, "recordings": ["overview_clean.mp4", "overhead_clean.mp4",
                "web_feedback.mp4"], "timeline": True, "checkpoint_resume": True, "physical_control": False}}
