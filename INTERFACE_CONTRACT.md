# v0.3 接口冻结

Scope and acceptance follow PRD v1.0 and the launch instructions dated 2026-12-03. The sealed v0.2-E is the development baseline. C/D is historical regression. The E independent audit, five-step P3 interrupted run and B2 (geometric candidates, full skill preflight and retry) are retained. On the frozen main budget, B2 and joint planning each completed 30/42. Product gates evaluate execution and evidence independently of a research advantage.

## Coordinates and physical registry

`table_v03` is a right-handed frame at the centre of the tabletop surface, measured in metres and radians. +X follows the T-slots toward the right FR3, +Y points toward the back and +Z points up. The surface extends ±0.600 m in X and Y. `world_from_bench_legacy` and `bench_legacy_from_table_v03` are distinct rigid transforms. Configured geometry is specified in millimetres at ingress. Quaternions use MuJoCo `[w,x,y,z]` order. Preserve the E arm, tool and base-to-base models.

`configs/module_registry.json` specifies module patterns, vial specifications and start assignments. `configs/layouts/<id>.json` specifies docks, fixed stations and module placements. The standard dock interface remains `ChemClaw Dock v0.1`. Layout speed, capacities and positions are explicit config. An operational dock is merely a candidate until a full relevant skill chain passes preflight. Layout and fixture values remain estimated until measured.

| Instance | Pattern | Vial assignment |
| --- | --- | --- |
| M01 | stock2 | V-ZN-STOCK, V-WATER |
| M02 | stock2 | V-L-STOCK, empty pocket |
| M03 | work3 | V-W32, V-W64, V-W80 |
| M04 | sample9 | V-S01 … V-S09 |
| M05 | sample9 | V-C01 … V-C09 |

Slot IDs are one-based decimal strings. `V-*` identifies a physical bottle, `CAP-*` identifies its dedicated lid, and `W*`, `S*`, `C*` identify samples. Working liquids use the nominal 20 mL bottle fit used by the stock rack to limit the MVP to two bottle families. Use station IDs `clamp`, `cap_parking`, `tip_rack`, `tip_waste`, `liquid_waste`. `TIP-001` through `TIP-096` start in row-major tip slots 1–96. The cap lot starts on the vials. Cap pockets start empty.

World snapshot (`chemclaw.campaign.world.v2`) fields include `run_id`, `layout_id`, `world_revision`, `last_event_seq`, `sim_time_s`, `status`, `modules`, `vials`, `caps`, `tips`, `samples`, `inventory`, `device`, `done`, and `motion_checkpoint`. Instance maps use IDs as keys. Location is an exclusive tagged object:

- Module `{"kind":"dock","dock_id":"D1"}` or in-flight `{"kind":"held","arm":"R"}`.
- Vial `{"kind":"slot","module_id":"M01","slot_id":"1"}`, `{"kind":"station","station_id":"clamp","slot_id":"1"}`, or held.
- Cap `{"kind":"vial","vial_id":"V-W32"}`, `{"kind":"station","station_id":"cap_parking","slot_id":"1"}`, or held.
- Tip `{"kind":"station","station_id":"tip_rack","slot_id":"1"}`, `{"kind":"attached","arm":"L"}`, or `{"kind":"station","station_id":"tip_waste","slot_id":"1"}`. Waste slots are sequential deposit identifiers.
- `{"kind":"unknown"}` locks dependent actions pending verification.

`vials[id]` includes `spec_id` (`20ml` or `2ml`), `cap_id`, `stock_id` or `sample_id`, and `liquid`. `liquid` has `volume_uL` (integer), `amounts_nmol` and `source_uL` (map values serialized as exact rational strings). Media `zn`, `ligand`, and `water` are nominal accounts. Mixtures track nominal component balance through withdrawal, transfer, and waste.

## Protocol and motion

Compiler outputs `chemclaw.campaign.plan.v2` with `steps`, `targets`, and `requirements`. A step has `id`, `phase`, `kind`, optional `vial_id`, `sample_id`, `tip_id`, `volume_uL`, `module_id`, `dock_id`, `slot_id`, and `depends_on` (array of step IDs). Skill kinds: `open_vial`, `close_vial`, `attach_tip`, `eject_tip`, `aspirate`, `dispense`, `mix`, `relocate_module`; `archive` is logical finalisation after validated geometry and state. `open_vial` moves the bottle to the fixed-clamp service, tracks its lid to a cap slot and returns the bottle to its assigned validated operation slot. `close_vial` uses the same cap in reverse, returning it to the bottle's assigned slot. Closed sample relocation is independent from sample identity. Any proposed short open-bottle route requires explicit geometry checking and protocol permission. Separate start/end world dictionaries make these intermediate branches externally testable without allowing web code to update world state.

`scene.Workcell(layout_id)` owns model, meshes, layout, arm frames and target geometry. It exposes `model`, `new_data(world)`, `position(world, entity_id)` in world metres, and `describe()` for the API. Optional geometric affordances and helpers reside in the scene module. Scene and skills communicate in world metres. `motion.MotionBackend(layout_id)` provides `preflight(step, before, after)`, where `before` and `after` are read-only simulated projections and the result is an opaque plan. `execute(plan, on_frame=None)` applies verified states on separate live MuJoCo data. It returns a JSON-ready dictionary (finite data only) with `duration_s`, `checkpoint`, `audit`, `trajectory` and `pose_readback`. Motion failures use `MotionRejected(reason, details)` and retain evidence. A runtime without successful readback and audit cannot commit a physical step. The planned final state is never used as substitute for readback. Motion and scene may extend this contract by adding fields, keeping these names and meanings.

## Events and interfaces

SQLite owns the status and event stream. Snapshot and events derive from one transaction. Only the runtime commits physical/chemical state. `schema=chemclaw.campaign.event.v2` includes `run_id`, `seq`, `world_revision`, `sim_time_s`, `wall_time_utc`, `phase_id`, `step_id`, `attempt`, `transaction_id`, `kind`, `actor`, `subject_id`, `source_id`, `volume_uL`, `location`, `evidence`, and `status`; optional details include `reason`, `progress`, `trajectory`, and `changes`. Status is independent of position evidence. A commit includes an atomic projection delta, so replay can reconstruct every state from the initial event and committed deltas.

API root `/api/v2`, HTTP JSON unless stated. `GET /capabilities` lists protocols, layouts and controller. `POST /protocols/compile` accepts `{"protocol_id":"zif8_screen_v1","profile":"full","layout_id":"grid"}`; `profile=mini` is an independent integration fixture. `GET /runs` lists existing runs; `POST /runs` accepts the compile fields and an `Idempotency-Key` header. `GET /runs/{id}/snapshot` returns current state, `GET /runs/{id}/events?after_seq=N` returns `{"events":[...]}`, and `/stream?after_seq=N` uses SSE `id: <seq>` with the complete event in `data:`. `/samples`, `/workspace`, `/report`, `/video-index` and `/frame?camera=overview|overhead|clamp` expose the corresponding projections; frame response is `image/png` with `X-Event-Seq`. `POST /runs/{id}/control` takes `{"action":"pause|resume|stop"}` with a distinct `Idempotency-Key` each time. Time and progress are committed runtime data. `/api/workbench` remains with the historical service. The new workbench uses localhost and simulation only.
