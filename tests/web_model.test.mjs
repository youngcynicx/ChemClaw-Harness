import assert from "node:assert/strict";
import test from "node:test";
import { EventJournal, numberText, sampleRows } from "../web/model.mjs";
import { overviewMetrics, reportView } from "../web/views.mjs";

test("reads nested recipe and committed bottle position together", () => {
  const world = {
    samples: { C01: { target: { target_zn_mM: "8/5", target_ligand_ratio: 8 }, vial_id: "V-C01" } },
    vials: { "V-C01": { cap_id: "CAP-C01", location: { kind: "slot", module_id: "M05", slot_id: "1" } } },
    caps: { "CAP-C01": { location: { kind: "vial", vial_id: "V-C01" } } },
    modules: { M05: { location: { kind: "dock", dock_id: "D3" } } },
  };
  const [sample] = sampleRows(world);
  assert.equal(sample.dockId, "D3");
  assert.equal(sample.capState, "封盖");
  assert.equal(numberText(sample.target_zn_mM, "mM"), "1.6 mM");
  assert.equal(sample.target_ligand_ratio, 8);
});

test("protocol progress uses the committed DAG count and reports relocations separately", () => {
  const html = overviewMetrics({ snapshot: { done: new Array(108), total: 105,
    progress: { completed_steps: 105, total_steps: 105, relocations: 3 } }, journal: { events: [] } });
  assert.match(html, /105 \/ 105/);
  assert.match(html, /3 次已提交重构/);
  assert.doesNotMatch(html, /108 \/ 105/);
});

test("report video uses only verified same-run artifact routes", () => {
  const id = "ZIF8-TEST";
  const html = reportView({ id, snapshot: { samples: {}, status: "completed" }, journal: { events: [] }, latencies: [],
    videoIndex: { assets: [{ name: "overview.mp4", url: `/api/v2/runs/${id}/files/overview.mp4` },
      { name: "external", url: "https://example.invalid/overview.mp4" }],
      events: [{ event_seq: 4, video_time_s: 2, fast_forward: true }] } });
  assert.match(html, /report-video/);
  assert.match(html, /overview\.mp4/);
  assert.match(html, /时钟快进/);
  assert.doesNotMatch(html, /example\.invalid/);
});

test("event journal closes a gap without duplicating a replayed event", () => {
  const journal = new EventJournal("ZIF8-TEST");
  const event = seq => ({ run_id: "ZIF8-TEST", seq, kind: "test" });
  assert.deepEqual(journal.append([event(2)]), []);
  assert.deepEqual(journal.append([event(1), event(1)]).map(item => item.seq), [1, 2]);
  assert.equal(journal.cursor, 2);
});
