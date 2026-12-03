# Campaign API v2

The workbench runs on `127.0.0.1`. All API calls operate on simulation runs. HTTP JSON uses UTF-8. The v0.2 workbench retains its original entry point in the historical package.

| Method | Endpoint | Response |
| --- | --- | --- |
| GET | `/api/v2/capabilities` | Simulation controller, profiles, layout IDs and camera names |
| POST | `/api/v2/protocols/compile` | Versioned protocol DAG, recipes, resource and tip counts. Motion feasibility is checked during planning |
| GET | `/api/v2/runs` | `runs` array with run IDs, protocol, profile, layout, creation time and current status |
| POST | `/api/v2/runs` | `run_id`, `status`, `last_event_seq` |
| GET | `/api/v2/runs/{id}/snapshot` | `chemclaw.campaign.world.v2` at a single committed sequence |
| GET | `/api/v2/runs/{id}/events?after_seq=0` | `events` array and `last_event_seq`, from the same read transaction |
| GET | `/api/v2/runs/{id}/stream?after_seq=0` | SSE with event sequence IDs, reconnect replay and keepalive |
| GET | `/api/v2/runs/{id}/workspace` | Exact scene configuration, position projections, module/cap/vial mappings |
| GET | `/api/v2/runs/{id}/samples` | Sample passports at the supplied revision and sequence |
| GET | `/api/v2/runs/{id}/frame?camera=overview` | Authoritative MuJoCo PNG, `X-Event-Seq`, `X-Frame-Time`, `X-Sim-Time`, `X-Skill-Time` |
| POST | `/api/v2/runs/{id}/control` | Accepted request sequence and status. Physical safe-point confirmation arrives as an event |
| GET | `/api/v2/runs/{id}/report` | Current report, audit and finished artifact links |
| GET | `/api/v2/runs/{id}/video-index` | Recording index after encoding |

Run creation and control both require a unique `Idempotency-Key` header. A repeated key and identical input return the recorded response. A changed payload with the same key returns HTTP 409. The store admits one active run in a directory. Preview and SSE reads do not write world state. Time measurements use seconds, position in world coordinates uses metres, and table layout geometry uses millimetres. Liquid volume uses integral µL and nominal solute amounts use rational nmol strings.

```json
{"protocol_id":"zif8_screen_v1","profile":"mini","layout_id":"grid"}
```

```json
{"action":"pause"}
```

Every event has `schema`, `run_id`, `seq`, `world_revision`, `sim_time_s`, `wall_time_utc`, `phase_id`, `step_id`, `attempt`, `transaction_id`, `kind`, `actor`, `subject_id`, `source_id`, `volume_uL`, `location`, `evidence`, `status`, and `changes`. Null values identify fields inapplicable to that event. `changes` replaces only the top-level state fields listed. Apply it in order from `campaign.created` to reconstruct the same snapshot. Trajectory events add `trajectory`, `trajectory_sha256`, `audit` and the MuJoCo pose `readback`.

Pause and stop are acknowledged at safe skill boundaries. If the process restarts with an outstanding physical intent, the runtime verifies a durable matching readback receipt and resumes from that commit. Where readback is uncertain, it records a stopped state with the unresolved intent and preserves the last committed inventory. Progress uses committed DAG step IDs.
