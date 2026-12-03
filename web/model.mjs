const numbers = new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 2 });
const clock = new Intl.DateTimeFormat("zh-CN", {
  timeZone: "Asia/Shanghai", hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23",
});

export const statusLabels = {
  queued: "已排队", planning: "规划中", running: "执行中", waiting: "等待老化",
  pause_requested: "已请求暂停", paused: "已暂停", recovering: "恢复中",
  completed: "已完成", failed: "运行失败", stopped: "已停止", stop_requested: "已请求停止",
  ready: "备用", registered: "已登记", preparing: "制备中", mixed: "已混匀",
  capped: "已封盖", aging: "老化中", ready_for_sampling: "可取样", sampled: "已取样", prepared_sim: "工作液已制备",
  prepared_and_archived_sim: "仿真归档", archived: "已归档", interrupted: "已中断",
  committed: "已提交", verified_sim: "仿真已核验", planned: "计划", observed_sim: "仿真读回", rejected: "已拒绝",
  pending: "待确认", blocked: "受阻", unknown: "未知", not_measured: "未测量",
};

export const phaseLabels = {
  working: "工作液制备", working_liquids: "工作液制备", preparation: "工作液制备", synthesis: "反应配制",
  aging: "老化", sampling: "取样", characterization: "表征制样", archive: "归档",
  setup: "运行准备", preflight: "预检", layout: "空间重构",
};

export const terminal = new Set(["completed", "failed", "stopped"]);
export const stateText = value => statusLabels[value] ?? value ?? "—";
export const phaseText = value => phaseLabels[value] ?? value ?? "—";

export function tone(value) {
  if (["failed", "blocked", "rejected", "unknown", "interrupted"].includes(value)) return "failure";
  if (["queued", "waiting", "planning", "recovering", "paused", "pending", "pause_requested",
    "stop_requested"].includes(value)) return "pending";
  if (["running", "completed", "committed", "verified_sim", "prepared_and_archived_sim"].includes(value)) return "ok";
  return "neutral";
}

export function numberText(value, unit = "") {
  const present = typeof value === "number" || (typeof value === "string" && value.trim());
  if (!present) return "—";
  const ratio = typeof value === "string" && /^(-?\d+)\/([1-9]\d*)$/.exec(value);
  const numeric = ratio ? Number(ratio[1]) / Number(ratio[2]) : Number(value);
  const formatted = Number.isFinite(numeric) ? numbers.format(numeric) : String(value);
  return unit ? formatted + " " + unit : formatted;
}

export function timeText(value) {
  if (value == null || value === "") return "—";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "—" : clock.format(date);
}

export function duration(value) {
  if (value == null || value === "" || !Number.isFinite(Number(value))) return "—";
  const seconds = Number(value);
  if (seconds < 60) return numberText(seconds, "s");
  const whole = Math.floor(seconds);
  const hours = Math.floor(whole / 3600);
  const minutes = Math.floor(whole / 60) % 60;
  const remainder = whole % 60;
  return (hours ? hours + " h " : "") + minutes + " min " + remainder + " s";
}

export function records(value, idKey = "id") {
  if (Array.isArray(value)) return value.filter(item => item && typeof item === "object");
  return Object.entries(value ?? {}).filter(([, item]) => item && typeof item === "object")
    .map(([id, item]) => ({ [idKey]: id, ...item }));
}

export function sampleRows(snapshot) {
  return records(snapshot?.samples, "sample_id").map(sample => {
    const vialId = sample.vial_id ?? sample.container_id ?? "V-" + sample.sample_id;
    const vial = snapshot.vials?.[vialId] ?? {};
    const capId = sample.cap_id ?? vial.cap_id;
    const cap = snapshot.caps?.[capId];
    const location = vial.location ?? sample.location;
    const capState = cap?.location?.kind === "vial" && cap.location.vial_id === vialId ? "封盖"
      : cap?.location?.kind === "unknown" ? "未知" : cap ? "已开盖" : sample.cap_state ?? "—";
    const dockId = snapshot.modules?.[location?.module_id]?.location?.dock_id ?? location?.dock_id;
    return {
      ...sample.target, ...sample, vialId, capId, capState, capLocation: cap?.location,
      location, dockId, liquid: vial.liquid ?? sample.liquid,
      processState: sample.process_state ?? sample.status,
      parentId: sample.parent_id ?? sample.parent_sample_id,
      evidence: vial.position_evidence ?? sample.position_evidence ?? sample.evidence,
      group: sample.sample_id?.[0],
    };
  }).sort((a, b) => a.sample_id.localeCompare(b.sample_id));
}

export function locationText(location, dock) {
  if (!location) return "—";
  switch (location.kind) {
    case "slot": return [dock ?? location.dock_id, location.module_id, "槽 " + location.slot_id].filter(Boolean).join(" / ");
    case "dock": return location.dock_id ?? "—";
    case "station": return [stationNames[location.station_id] ?? location.station_id, location.slot_id].filter(Boolean).join(" / ");
    case "held": case "attached": return (location.arm === "L" ? "左臂" : "右臂") + "持有";
    case "vial": return location.vial_id;
    case "unknown": return "位置未知";
    default: return "—";
  }
}

export const stationNames = {
  clamp: "固定夹爪", cap_parking: "盖暂存", tip_rack: "洁净枪头",
  tip_waste: "废枪头", liquid_waste: "废液",
};

export class EventJournal {
  constructor() {
    this.cursor = 0;
    this.events = [];
    this.pending = new Map();
  }

  append(items) {
    for (const event of items) {
      if (Number.isSafeInteger(event.seq) && event.seq > this.cursor && !this.pending.has(event.seq)) {
        this.pending.set(event.seq, event);
      }
    }
    const added = [];
    while (this.pending.has(this.cursor + 1)) {
      this.cursor += 1;
      const event = this.pending.get(this.cursor);
      this.pending.delete(this.cursor);
      this.events.push(event);
      added.push(event);
    }
    return added;
  }

  forSubject(...ids) {
    const subjects = new Set(ids.filter(Boolean));
    return this.events.filter(event => [
      event.subject_id, event.vial_id, event.sample_id, event.source_id, event.details?.sample_id,
    ].some(id => subjects.has(id)));
  }
}
