"""Generate a coherent report from one committed event prefix."""

import csv
from html import escape
from io import StringIO
from pathlib import Path

from .runtime import atomic_write, write_json
from .store import dumps, replay
from .world import passports, total, verify_world


SAMPLE_COLUMNS = ("sample_id", "container_id", "parent_id", "target_zn_mM", "target_ligand_ratio", "nominal_zn_mM",
                  "nominal_volume_uL", "cap_state", "process_state", "dock_id", "module_id", "slot_id", "position_evidence",
                  "measurement_status", "last_event_seq", "dilution")


def report_data(store, run_id):
    events = store.events(run_id)["events"]
    world = replay(events)
    plan, _ = store.definition(run_id)
    physical = [event for event in events if event.get("trajectory")]
    return {"run_id": run_id, "schema": "chemclaw.campaign.report.v2", "mode": "mujoco", "status": world["status"],
            "world_revision": world["world_revision"], "last_event_seq": world["last_event_seq"],
            "layout_id": world["layout_id"], "protocol_id": plan["protocol_id"], "profile": plan["profile"],
            "sim_time_s": world["sim_time_s"], "started_wall_utc": world.get("started_wall_utc"),
            "ended_wall_utc": world.get("ended_wall_utc"), "progress": world["progress"], "inventory": world["inventory"],
            "liquid_balance": {"initial": world["initial_liquid"], "current": total(world)},
            "stocks": {vial["stock_id"]: vial["liquid"] for vial in world["vials"].values() if vial["stock_id"]},
            "samples": passports(world), "verification": verify_world(world, plan), "last_error": world.get("last_error"),
            "physical_state": world["physical_state"], "measurement_status": "not_measured",
            "execution_evidence": {"verified_skill_trajectories": len(physical),
                                   "verified_trajectory_events": [event["seq"] for event in physical],
                                   "rejected_candidates": sum(event["kind"] == "layout.candidate_rejected" for event in events),
                                   "layout_moves": sum(event["kind"] == "layout.placed.committed" for event in events)},
            "limitations": ["Nominal kinematic MuJoCo simulation and model-based liquid accounting.",
                            "No measurement of product identity, particle size or yield.",
                            "Discrete independent dense audit of the declared model, with geometry provenance in the CAD manifest."]}


def _csv_bytes(rows, columns):
    stream = StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=columns, extrasaction="ignore")
    writer.writeheader()
    writer.writerows(rows)
    return stream.getvalue().encode("utf-8-sig")


def _html(data):
    def cell(value):
        return escape("" if value is None else str(value))

    columns = ("sample_id", "target_zn_mM", "nominal_volume_uL", "cap_state", "process_state", "dock_id", "module_id", "slot_id")
    headings = "".join(f"<th scope='col'>{cell(key)}</th>" for key in columns)
    rows = "".join("<tr>" + "".join(f"<td>{cell(sample.get(key))}</td>" for key in columns) + "</tr>"
                   for sample in data["samples"])
    balance = data["liquid_balance"]
    status = cell(data["status"])
    reason = data["last_error"] or {}
    error = f"<p>Last runtime error · {cell(reason['reason'])}</p>" if reason else ""
    return f"""<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{cell(data['run_id'])} · ChemClaw report</title>
<style>body{{font:16px system-ui;background:#f5f7f9;color:#142937;margin:3rem auto;max-width:78rem;padding:0 1.6rem}}
table{{border-collapse:collapse;width:100%;font-size:14px;background:white}}th,td{{text-align:left;border-bottom:1px solid #cbdde3;padding:.7rem}}
th{{background:#e4eef3}}a{{color:#035b80}}.scroller{{overflow:auto}}h1{{font-weight:650}}footer{{padding-top:2rem}}</style>
<main><p>ChemClaw Harness v0.3 · MuJoCo</p><h1>{cell(data['run_id'])}</h1>
<p>{status} · {cell(data['profile'])} · {cell(data['layout_id'])} · event {cell(data['last_event_seq'])}</p>{error}
<h2>Nominal material balance</h2><p>{cell(balance['initial']['volume_uL'])} µL initially, {cell(balance['current']['volume_uL'])} µL in the latest committed state. Measurements are pending.</p>
<h2>Sample passports</h2><div class="scroller"><table><thead><tr>{headings}</tr></thead><tbody>{rows}</tbody></table></div>
<footer><a href="samples.csv">Samples CSV</a> · <a href="inventory.csv">Inventory CSV</a> · <a href="events.jsonl">Events JSONL</a> · <a href="report.json">Report JSON</a> · <a href="report.md">Markdown</a></footer></main></html>"""


def _markdown(data):
    balance = data["liquid_balance"]
    status = data["status"]
    lines = [f"# {data['run_id']}", "", f"{status} · {data['layout_id']} · {data['profile']} · event {data['last_event_seq']}",
             "", f"Nominal material balance {balance['initial']['volume_uL']} → {balance['current']['volume_uL']} µL.", "",
             "| Sample | Volume µL | Cap | State | Dock | Module | Slot |", "| --- | ---: | --- | --- | --- | --- | --- |"]
    for sample in data["samples"]:
        keys = ("sample_id", "nominal_volume_uL", "cap_state", "process_state", "dock_id", "module_id", "slot_id")
        row = [str(sample.get(key) or "—") if key != "nominal_volume_uL" else str(sample[key]) for key in keys]
        lines.append("| " + " | ".join(row) + " |")
    lines += ["", "Material measurements remain unmeasured in this simulation.", "",
              "[Events](events.jsonl) · [Inventory](inventory.csv) · [Independent audit](audit.json)", ""]
    return "\n".join(lines)


def export_report(store, path, run_id):
    path = Path(path)
    data = report_data(store, run_id)
    events = store.events(run_id, limit=data["last_event_seq"])["events"]
    world = replay(events)
    stocks = [{"account": account, "volume_uL": value["volume_uL"], "amounts_nmol": dumps(value["amounts_nmol"]),
               "source_uL": dumps(value["source_uL"])} for account, value in data["stocks"].items()]
    for name in ("tip_liquid", "liquid_waste"):
        value = world["inventory"][name]
        stocks.append({"account": name, "volume_uL": value["volume_uL"], "amounts_nmol": dumps(value["amounts_nmol"]),
                       "source_uL": dumps(value["source_uL"])})
    audit = {"schema": "chemclaw.campaign.audit-index.v2", "run_id": run_id, "status": world["status"],
             "applied": [{"event_seq": event["seq"], "step_id": event["step_id"], "trajectory": event["trajectory"],
                          "sha256": event["trajectory_sha256"], "audit": event["audit"]} for event in events if event.get("trajectory")],
             "failures": [{"event_seq": event["seq"], "kind": event["kind"], "candidate": event.get("candidate"),
                           "reason": event.get("reason")} for event in events if event["status"] in {"failed", "rejected", "unknown"}]}
    atomic_write(path / "events.jsonl", "".join(dumps(event) + "\n" for event in events).encode("utf-8"))
    atomic_write(path / "samples.csv", _csv_bytes(data["samples"], SAMPLE_COLUMNS))
    atomic_write(path / "inventory.csv", _csv_bytes(stocks, ("account", "volume_uL", "amounts_nmol", "source_uL")))
    write_json(path / "final_world.json", world)
    write_json(path / "audit.json", audit)
    write_json(path / "report.json", data)
    atomic_write(path / "report.html", _html(data).encode("utf-8"))
    atomic_write(path / "report.md", _markdown(data).encode("utf-8"))
    return data
