import {
  duration, locationText, numberText, phaseText, records, sampleRows, stateText, stationNames,
  timeText, tone,
} from "./model.mjs";

const paths = {
  grid: '<rect x="3" y="3" width="7" height="7" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/><rect x="3" y="14" width="7" height="7" rx="1"/><rect x="14" y="14" width="7" height="7" rx="1"/>',
  camera: '<rect x="3" y="5" width="18" height="14" rx="2"/><circle cx="12" cy="12" r="3"/><path d="M6 8h1"/>',
  layout: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M10 4v16m-7-8h18"/>',
  vial: '<path d="M9 3h6m-5 0v6l-5 9a2 2 0 0 0 2 3h10a2 2 0 0 0 2-3l-5-9V3M8 15h8"/>',
  box: '<path d="M3 7l9-4 9 4v10l-9 4-9-4zM3 7l9 4 9-4m-9 4v10"/>',
  activity: '<path d="M3 13h5l3-7 4 12 2-5h4"/>',
  file: '<path d="M6 3h8l4 4v14H6zM14 3v5h4M9 12h6m-6 4h6"/>',
  chip: '<rect x="6" y="6" width="12" height="12" rx="2"/><path d="M9 3v3m6-3v3M9 18v3m6-3v3M3 9h3m-3 6h3m12-6h3m-3 6h3"/><rect x="10" y="10" width="4" height="4" rx="1"/>',
  server: '<rect x="3" y="4" width="18" height="6" rx="2"/><rect x="3" y="14" width="18" height="6" rx="2"/><path d="M7 7h.2M7 17h.2m4-10h6m-6 10h6"/>',
  check: '<path d="m5 12 4 4 10-10"/><circle cx="12" cy="12" r="9"/>',
  play: '<path d="m8 4 12 8-12 8z"/>',
  pause: '<path d="M8 5v14M16 5v14"/>',
  stop: '<rect x="6" y="6" width="12" height="12" rx="1"/>',
  clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
  arrow: '<path d="M6 12h12m-5-5 5 5-5 5"/>',
};

export function icon(name) {
  return '<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" '
    + 'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' + (paths[name] ?? "") + '</svg>';
}

export function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, character => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[character]);
}

function pill(text, appearance = "neutral") {
  return '<span class="pill" data-tone="' + esc(appearance) + '"><i></i>' + esc(text) + '</span>';
}

function panel(title, content, actions = "", extra = "") {
  return '<article class="panel ' + extra + '"><header class="panel-head"><h2>' + esc(title)
    + '</h2>' + actions + '</header><div class="section-body">' + content + '</div></article>';
}

function empty(text) {
  return '<div class="empty">' + esc(text) + '</div>';
}

function table(headers, rows, noRows, label) {
  if (!rows.length) return empty(noRows);
  return '<div class="table-viewport" role="region" tabindex="0" aria-label="' + esc(label) + '"><table><thead><tr>'
    + headers.map(header => '<th scope="col">' + esc(header) + '</th>').join("")
    + '</tr></thead><tbody>' + rows.join("") + '</tbody></table></div>';
}

function cells(values) {
  return '<tr>' + values.map(value => '<td>' + esc(value ?? "—") + '</td>').join("") + '</tr>';
}

function numberPair(numerator, denominator) {
  return numerator == null || denominator == null ? "—" : numerator + " / " + denominator;
}

function countReadyTips(snapshot) {
  return snapshot?.tips
    ? records(snapshot.tips).filter(item => item.location?.station_id === "tip_rack").length : null;
}

function eventDescription(event) {
  const kind = event.kind;
  const values = [
    event.reason, event.candidate?.reason, event.details?.reason, event.details?.message, event.details?.selection,
    event.message, event.step_id ?? event.candidate?.step_id ?? event.subject_id,
  ];
  const reason = values.find(value => typeof value === "string" && value);
  if (kind === "clock.advance") {
    const before = event.old_time_s ?? event.from_sim_time_s ?? event.details?.from_sim_time_s;
    const after = event.new_time_s ?? event.to_sim_time_s ?? event.details?.to_sim_time_s ?? event.sim_time_s;
    if (before != null) return duration(before) + " → " + duration(after);
  }
  return [reason, event.volume_uL != null ? numberText(event.volume_uL, "µL") : null].filter(Boolean).join(" · ") || "—";
}

function metric(name, value, note, symbol) {
  return '<dl class="panel metric"><dt>' + icon(symbol) + esc(name) + '</dt><dd>' + esc(value)
    + '<small>' + esc(note) + '</small></dd></dl>';
}

export function overviewMetrics(run) {
  const snapshot = run?.snapshot;
  const samples = sampleRows(snapshot).filter(sample => ["S", "C"].includes(sample.group));
  const archived = samples.filter(sample => ["archived", "prepared_and_archived_sim"].includes(sample.processState)).length;
  const progress = snapshot?.progress ?? {};
  const committed = progress.completed_steps ?? progress.completed ?? progress.done ?? progress.steps_done;
  const total = progress.total ?? progress.total_steps ?? progress.steps_total;
  const lastEvent = run?.journal.events.at(-1);
  const active = snapshot?.current_step;
  return '<div class="metric-grid">'
    + metric("样品归档", samples.length ? numberPair(archived, samples.length) : "—", "反应样品与表征样品", "vial")
    + metric("DAG 步骤", numberPair(committed, total),
      progress.reestimated ? "计划调整后重新估算" : active?.id ?? snapshot?.current_step_id
        ?? (progress.relocations ? "另有 " + progress.relocations + " 次已提交重构" : "已提交 / 当前计划"), "activity")
    + metric("模拟时钟", duration(snapshot?.sim_time_s), "事件时间 " + timeText(lastEvent?.wall_time_utc), "clock")
    + metric("洁净枪头", numberText(countReadyTips(snapshot)), "库存余量", "box")
    + '</div>';
}

export function compileView(data) {
  const targets = records(data.targets, "sample_id");
  const requirements = data.requirements ?? {};
  const stock = Object.entries(requirements.stock_uL ?? {}).map(([name, volume]) => name + " " + numberText(volume, "µL"));
  const summary = [
    ["DAG 步骤", numberText(data.steps?.length)],
    ["枪头用量", numberText(requirements.tips)],
    ["备用枪头", numberText(requirements.tip_reserve)],
    ["母液计划用量", stock.join(" · ") || "—"],
  ].map(([name, value]) => '<span>' + esc(name) + ' <strong>' + esc(value) + '</strong></span>').join("");
  const rows = targets.map(target => cells([
    target.sample_id, numberText(target.target_zn_mM, "mM"), numberText(target.target_ligand_ratio),
    numberText(target.volume_uL, "µL"), Object.entries(target.recipe_uL ?? {})
      .map(([name, value]) => name + " " + numberText(value, "µL")).join(" · ") || "—",
  ]));
  return '<div class="compile-info">' + summary + '</div>'
    + table(["样品", "Zn", "L/Zn", "目标体积", "投料配方"], rows, "没有可用配方。", "编译配方");
}

function rackSlotPosition(snapshot, workspace, sample) {
  const entity = sample.vialId;
  const recorded = workspace.vial_positions_mm?.[entity];
  if (Array.isArray(recorded)) return recorded;
  const location = sample.location;
  if (location?.kind !== "slot") return null;
  const dock = workspace.docks?.[sample.dockId];
  const module = snapshot.modules?.[location.module_id];
  const origin = dock?.xy_mm;
  const pattern = module?.pattern ?? module?.spec_id ?? workspace.modules?.[location.module_id]?.pattern;
  const offset = workspace.patterns?.[pattern]?.slots_mm?.[location.slot_id];
  if (!origin || !offset) return null;
  const yaw = (dock.yaw_deg ?? 0) * Math.PI / 180;
  return [
    origin[0] + Math.cos(yaw) * offset[0] - Math.sin(yaw) * offset[1],
    origin[1] + Math.sin(yaw) * offset[0] + Math.cos(yaw) * offset[1],
  ];
}

const dockPaint = {
  operational: ["#d0e9d7", "#6b947b"], buffer: ["#dfe7f6", "#7d96ba"],
  storage: ["#f2f0e3", "#a49d80"], blocked: ["#f5d2cd", "#bc7974"],
};

function svgRectangle(x, y, dimensions, yaw, details) {
  const [width, height] = dimensions;
  return '<rect x="' + (-width / 2) + '" y="' + (-height / 2) + '" width="' + width + '" height="' + height
    + '" transform="translate(' + x + ' ' + y + ') rotate(' + (-yaw) + ')" ' + details + '/>';
}

function finitePair(values) {
  return Array.isArray(values) && values.length >= 2 && values.slice(0, 2).every(Number.isFinite);
}

export function workspaceView(run, selected) {
  const workspace = run?.workspace;
  const snapshot = run?.snapshot;
  if (!workspace || !snapshot) return { map: empty("等待运行的场景配置。"), footer: "" };
  const size = workspace.table?.size_mm ?? workspace.table_mm;
  if (!finitePair(size) || size[0] <= 0 || size[1] <= 0) {
    return { map: empty("运行未提供可绘制的台面尺寸。"), footer: "" };
  }
  const [width, height] = size;
  const modules = records(snapshot.modules, "module_id");
  const docks = records(workspace.docks);
  const blocked = new Set(workspace.blocked ?? []);
  const planned = workspace.planned_modules ?? snapshot.planned_modules ?? {};
  const shapes = docks.map(dock => {
    const center = dock.xy_mm ?? dock.xyz_mm;
    if (!finitePair(center) || !finitePair(dock.size_mm)) return "";
    const [x, y] = center;
    const role = blocked.has(dock.id) ? "blocked" : dock.role;
    const color = dockPaint[role] ?? ["#e8eeea", "#849e91"];
    const module = modules.find(item => item.location?.dock_id === dock.id);
    const candidate = Object.entries(planned).find(([, item]) =>
      (typeof item === "string" ? item : item.location?.dock_id ?? item.dock_id) === dock.id);
    const yaw = Number.isFinite(dock.yaw_deg) ? dock.yaw_deg : 0;
    const shape = svgRectangle(x, -y, dock.size_mm, yaw,
      'rx="7" fill="' + color[0] + '" stroke="' + color[1] + '" stroke-width="3"');
    const target = candidate && candidate[0] !== module?.module_id
      ? svgRectangle(x, -y, dock.size_mm, yaw, 'class="module-target" rx="7"') : "";
    const title = [dock.id, module?.module_id, candidate ? "计划 " + candidate[0] : null].filter(Boolean).join(" / ");
    return '<g><title>' + esc(title) + '</title>' + shape + target
      + '<text x="' + x + '" y="' + (-y - dock.size_mm[1] / 2 - 9) + '" font-size="26" text-anchor="middle">'
      + esc([dock.id, module?.module_id].filter(Boolean).join(" · ")) + '</text></g>';
  }).join("");
  const fixtures = [...records(workspace.bases), ...records(workspace.stations)].map(fixture => {
    const center = fixture.xy_mm ?? fixture.xyz_mm;
    if (!finitePair(center)) return "";
    const [x, y] = center;
    const label = stationNames[fixture.id] ?? ("FR3 " + fixture.id);
    const shape = finitePair(fixture.size_mm)
      ? svgRectangle(x, -y, fixture.size_mm, Number.isFinite(fixture.yaw_deg) ? fixture.yaw_deg : 0,
        'rx="7" fill="#d7dcdb" stroke="#8d9e98" stroke-width="3"')
      : '<circle cx="' + x + '" cy="' + (-y) + '" r="25" fill="#668879"/>';
    return '<g>' + shape + '<text x="' + x + '" y="' + (-y + 8) + '" font-size="23" text-anchor="middle">'
      + esc(label) + '</text></g>';
  }).join("");
  const samples = sampleRows(snapshot).map(sample => {
    const xyz = sample.location?.kind === "unknown" ? null : rackSlotPosition(snapshot, workspace, sample);
    if (!finitePair(xyz)) return "";
    const [x, y] = xyz;
    const id = esc(sample.sample_id);
    const label = id + " " + esc(locationText(sample.location, sample.dockId));
    const active = sample.sample_id === selected ? ' aria-current="true"' : "";
    const paint = { W: "#205b9b", S: "#236446", C: "#6c4c79" };
    return '<g class="map-sample" tabindex="0" role="button" data-map-sample="' + id + '" aria-label="' + label + '"'
      + active + ' transform="translate(' + x + ' ' + (-y) + ')"><title>' + label + '</title><circle r="15" fill="'
      + (paint[sample.group] ?? "#20493a") + '" stroke="white" stroke-width="3"/>'
      + '<text text-anchor="middle" y="6" style="fill:white" font-size="14">' + id + '</text></g>';
  }).join("");
  const legend = [["operational", "操作 Dock"], ["storage", "储存"], ["buffer", "缓冲"], ["blocked", "受限"], ["target", "计划位置"]]
    .map(([role, label]) => '<span class="workspace-key"><i class="swatch ' + role + '"></i>' + label + '</span>').join("");
  const margin = 57;
  const view = [-width / 2 - margin, -height / 2 - margin, width + 2 * margin, height + 2 * margin];
  const map = '<svg viewBox="' + view.join(" ") + '" role="group" aria-label="依据台面配置与已提交样品位置绘制的俯视图">'
    + '<rect x="' + (-width / 2) + '" y="' + (-height / 2) + '" width="' + width + '" height="' + height
    + '" rx="12" stroke="#a4b4a9" stroke-width="3" fill="#edf2ee"/>'
    + '<text x="' + (-width / 2) + '" y="' + (-height / 2 - 15) + '" font-size="26">+Y 后侧</text>'
    + '<text x="' + (width / 2) + '" y="' + (height / 2 + 38) + '" font-size="24" text-anchor="end">+X →</text>'
    + shapes + fixtures + samples + '</svg>';
  return { map, footer: '<span>' + esc(width) + ' × ' + esc(height) + ' mm</span>' + legend };
}

export function armView(snapshot) {
  if (!snapshot) return "";
  const current = snapshot.current_step;
  const device = snapshot.device ?? {};
  const hold = Object.entries({
    ...snapshot.modules, ...snapshot.vials, ...snapshot.caps, ...snapshot.tips,
  }).filter(([, entity]) => ["held", "attached"].includes(entity.location?.kind));
  const side = arm => hold.filter(([, entity]) => entity.location.arm === arm).map(([id]) => id).join("、");
  const step = current?.id ?? snapshot.current_step_id ?? "—";
  const left = side("L") || device.tip_id || "—";
  const right = side("R") || device.held_id || "—";
  return [pill("操作 · " + step), pill("左臂持有 · " + left), pill("右臂持有 · " + right)].join("");
}

export function fixtureView(run) {
  const snapshot = run?.snapshot;
  if (!snapshot) return panel("服务工位", empty("等待仿真状态。"));
  const caps = records(snapshot.caps, "cap_id").filter(cap => cap.location?.station_id === "cap_parking");
  const clamped = records(snapshot.vials, "vial_id").filter(vial => vial.location?.station_id === "clamp");
  const rows = [
    cells(["固定夹爪", clamped.map(vial => vial.vial_id).join("、") || "空闲"]),
    ...caps.map(cap => cells(["盖暂存 / 槽 " + cap.location.slot_id, cap.cap_id])),
  ];
  if (!caps.length) rows.push(cells(["盖暂存", "空闲"]));
  return panel("服务工位", table(["位置", "已提交占用"], rows, "未登记工位。", "服务工位占用"));
}

function sampleFilter(group) {
  const options = [["all", "全部"], ["W", "工作液"], ["S", "反应样品"], ["C", "表征样品"]];
  return '<label>分组<select id="sample-filter" aria-label="筛选样品分组">' + options.map(([name, label]) =>
    '<option value="' + name + '"' + (name === group ? ' selected' : "") + '>' + label + '</option>').join("") + '</select></label>';
}

function sampleTable(rows, selected) {
  const results = rows.map(sample => '<tr' + (sample.sample_id === selected ? ' aria-selected="true"' : "") + '>'
    + '<td><button class="link-button sample-key" type="button" data-sample="' + esc(sample.sample_id)
    + '">' + esc(sample.sample_id) + '</button></td>'
    + [numberText(sample.target_zn_mM, "mM"), numberText(sample.target_ligand_ratio),
      numberText(sample.liquid?.volume_uL ?? sample.nominal_volume_uL, "µL"), sample.capState,
      stateText(sample.processState), locationText(sample.location, sample.dockId)]
      .map(value => '<td>' + esc(value) + '</td>').join("") + '</tr>');
  return table(["样品", "目标 Zn", "目标 L/Zn", "当前体积", "瓶盖", "处理状态", "位置"],
    results, "当前没有此分组的样品。", "样品配方与位置");
}

function passport(sample, run) {
  if (!sample) return panel("数字护照", empty("选择样品查看配方、谱系与历史。"));
  const snapshot = run.snapshot;
  const latest = run.journal.forSubject(sample.sample_id, sample.vialId, sample.capId).slice(-7).reverse();
  const quantities = Object.entries(sample.liquid?.amounts_nmol ?? {}).map(([component, amount]) =>
    component + " " + numberText(amount, "nmol")).join(" · ");
  const agingStart = sample.reaction_started_s ?? sample.aging_started_s ?? sample.reaction_start_s ?? sample.aging_start_s;
  const agingTarget = sample.aging_ready_s ?? sample.ready_at_s
    ?? (typeof agingStart === "number" && typeof sample.aging_seconds === "number" ? agingStart + sample.aging_seconds : null);
  const agingEnd = sample.deadline_s ?? sample.sampling_deadline_s ?? sample.sampling_latest_s;
  const remaining = agingTarget == null || snapshot.sim_time_s == null ? "—" : duration(Math.max(0, agingTarget - snapshot.sim_time_s));
  const rows = [
    ["容器", sample.vialId], ["瓶盖", sample.capId], ["盖当前位置", locationText(sample.capLocation)],
    ["母样品 / 工作液", sample.parentId ?? sample.working_sample_id], ["账面组分", quantities],
    ["名义稀释", sample.dilution ? numberText(sample.dilution, "×") : null],
    ["老化起点", duration(agingStart)], ["可取样 / 截止", [duration(agingTarget), duration(agingEnd)].join(" / ")],
    ["距老化目标", remaining], ["位置证据", stateText(sample.evidence)],
    ["材料检测", stateText(sample.measurement_status ?? "not_measured")],
  ];
  const history = latest.length ? '<ol class="passport-history">' + latest.map(event => '<li>' + esc(event.kind)
    + '<small>#' + esc(event.seq) + ' · ' + esc(eventDescription(event)) + '</small></li>').join("") + '</ol>' : "";
  return panel("数字护照 " + sample.sample_id, '<dl class="passport-data">'
    + rows.map(([name, value]) => '<dt>' + esc(name) + '</dt><dd>' + esc(value || "—") + '</dd>').join("")
    + '</dl>' + history, '<button class="button button-outline" type="button" data-locate="'
    + esc(sample.sample_id) + '">查看位置 ' + icon("arrow") + '</button>', "panel-shift");
}

export function samplesView(run, options) {
  const rows = sampleRows(run?.snapshot);
  const matches = rows.filter(item => options.group === "all" || item.group === options.group);
  const sample = rows.find(item => item.sample_id === options.selected);
  const title = options.overview ? "样品矩阵" : "样品与表征制样";
  const filters = '<div class="data-actions">' + sampleFilter(options.group)
    + (options.overview ? '<a class="button button-outline" href="#samples">全部档案</a>' : "") + '</div>';
  const right = options.overview && !sample ? miniActivity(run) : passport(sample, run);
  return '<div class="detail-grid">' + panel(title, sampleTable(matches, options.selected), filters) + right + '</div>';
}

function eventRows(events) {
  return events.map(event => '<tr><td class="sequence">#' + esc(event.seq) + '</td>'
    + '<td>' + esc(timeText(event.wall_time_utc)) + '</td><td>' + esc(phaseText(event.phase_id))
    + '</td><td class="mono">' + esc(event.kind) + '</td><td>'
    + esc(event.subject_id ?? event.candidate?.vial_id ?? event.candidate?.module_id ?? "—")
    + '</td><td class="long-cell">' + esc(eventDescription(event)) + '</td><td>'
    + pill(stateText(event.status), tone(event.status)) + '</td></tr>');
}

export function miniActivity(run) {
  const events = run?.journal.events.slice(-5).reverse() ?? [];
  const list = events.length ? '<ol class="mini-activity">' + events.map(event => '<li><strong>' + esc(event.kind)
    + '</strong><small>#' + esc(event.seq) + ' · ' + esc(eventDescription(event)) + '</small></li>').join("") + '</ol>'
    : empty("等待运行写入事件。");
  return panel("最近事件", list, '<a class="button button-outline" href="#activity">全部记录</a>');
}

export function activityView() {
  const filters = '<div class="data-actions"><label>对象 / 事件<input id="activity-filter" type="search" '
    + 'placeholder="S01、步骤、碰撞"></label><label>类型<select id="activity-kind"><option value="all">全部</option>'
    + '<option value="failure">失败 / 拒绝</option><option value="layout">布局与规划</option>'
    + '<option value="control">运行控制</option><option value="liquid">移液账目</option></select></label></div>';
  return panel("持久化事件", '<div id="activity-table"></div>', filters);
}

export function activityTable(run, searchTerm, kind) {
  const search = searchTerm.trim().toLowerCase();
  const all = run?.journal.events ?? [];
  const matches = all.filter(event => {
    const name = String(event.kind);
    const fields = [event.seq, name, event.subject_id, event.source_id, event.step_id, eventDescription(event)];
    if (search && !fields.some(value => String(value ?? "").toLowerCase().includes(search))) return false;
    if (kind === "failure") return /fail|reject|collision|error|unknown/.test(name) || tone(event.status) === "failure";
    if (kind === "layout") return /layout|plan|module/.test(name);
    if (kind === "control") return /pause|resume|stop|recover/.test(name);
    if (kind === "liquid") return /aspirate|dispense|liquid|mix/.test(name);
    return true;
  });
  const message = matches.length ? "显示最近 " + Math.min(matches.length, 300) + " 条，共 " + matches.length + " 条匹配" : "";
  return (message ? '<p class="report-note">' + esc(message) + '</p>' : "")
    + table(["序号", "提交时间", "阶段", "事件", "对象", "证据摘要", "状态"],
      eventRows(matches.slice(-300).reverse()), "没有符合条件的事件。", "持久化运行事件");
}

export function inventoryView(run) {
  const snapshot = run?.snapshot;
  if (!snapshot) return panel("物料账目", empty("选择运行后查看已提交物料账目。"));
  const inventory = snapshot.inventory ?? {};
  const stock = records(snapshot.vials, "vial_id").filter(vial => vial.stock_id);
  const working = sampleRows(snapshot).filter(sample => sample.group === "W");
  const initial = inventory.initial_stock_uL ?? run?.plan?.requirements?.initial_stock_uL ?? snapshot.initial_liquid?.source_uL ?? {};
  const stockRows = stock.map(vial => {
    const volume = vial.liquid?.volume_uL;
    const start = initial[vial.stock_id];
    return cells([vial.stock_id, numberText(start, "µL"), numberText(volume, "µL"),
      numberText(start != null && volume != null ? start - volume : null, "µL")]);
  });
  const workRows = working.map(sample => cells([sample.sample_id, numberText(sample.liquid?.volume_uL, "µL"),
    locationText(sample.location, sample.dockId), stateText(sample.processState)]));
  const resources = [
    cells(["洁净枪头", numberText(countReadyTips(snapshot)),
      numberText(inventory.clean_tip_capacity ?? Object.keys(snapshot.tips ?? {}).length)]),
    cells(["废枪头", numberText(inventory.tip_waste_used ?? inventory.waste_tips?.length
      ?? records(snapshot.tips).filter(item => item.location?.station_id === "tip_waste").length),
    numberText(inventory.tip_waste_capacity)]),
    cells(["废液", numberText(inventory.liquid_waste?.volume_uL ?? inventory.waste_liquid_uL, "µL"),
      numberText(inventory.liquid_waste_capacity_uL, "µL")]),
  ];
  const warnings = inventory.warnings ?? [];
  const resourceInfo = (Array.isArray(warnings) && warnings.length
    ? '<ul class="report-list">' + warnings.map(warning => '<li>' + esc(warning.message ?? warning) + '</li>').join("") + '</ul>' : "")
    + table(["资源", "当前数量", "容量"], resources, "暂无资源记录。", "耗材及废弃物");
  return '<div class="detail-grid"><div class="stack">'
    + panel("母液", table(["资源", "初始", "剩余", "消耗"], stockRows, "没有母液读回。", "母液余量"))
    + panel("工作液", table(["样品", "剩余", "位置", "状态"], workRows, "没有工作液读回。", "工作液余量"))
    + '</div>' + panel("耗材与废弃物", resourceInfo) + '</div>';
}

function artifactLink(value, runId) {
  if (typeof value === "object" && value !== null) value = value.url ?? value.href ?? value.path;
  if (typeof value !== "string") return null;
  const prefix = "/api/v2/runs/" + encodeURIComponent(runId) + "/files/";
  try {
    const path = new URL(value, "http://localhost");
    if (path.origin === "http://localhost" && path.pathname.startsWith(prefix) && !path.search && !path.hash) return path.pathname;
  } catch {
    return null;
  }
  return null;
}

function artifactEntries(value) {
  if (Array.isArray(value)) return value.map(item => [item.name ?? item.format ?? item.camera ?? "文件", item]);
  return Object.entries(value ?? {});
}

export function reportView(run) {
  if (!run?.snapshot) return panel("运行报告", empty("等待已提交的运行记录。"));
  const report = run.report ?? {};
  const snapshot = run.snapshot;
  const index = run.videoIndex ?? {};
  const exports = artifactEntries(report.exports ?? report.artifacts).filter(([, value]) => artifactLink(value, run.id));
  const videos = artifactEntries(index.assets ?? index.videos ?? report.videos).filter(([, value]) => artifactLink(value, run.id));
  const errors = run.journal.events.filter(event => /fail|reject|unknown/.test(event.kind)
    || tone(event.status) === "failure");
  const balance = report.material_balance ?? report.balance;
  const material = balance ? Object.entries(balance).filter(([, value]) =>
    typeof value === "number" || typeof value === "boolean" || typeof value === "string") : [];
  const summaryRows = [
    cells(["运行 ID", run.id]), cells(["运行状态", stateText(snapshot.status)]),
    cells(["世界版本 / 事件", numberPair(snapshot.world_revision, snapshot.last_event_seq)]),
    cells(["材料检测", stateText(report.measurement_status ?? "not_measured")]),
    cells(["总体积 · 初始 / 末态", report.liquid_balance
      ? numberText(report.liquid_balance.initial?.volume_uL, "µL") + " / " + numberText(report.liquid_balance.current?.volume_uL, "µL")
      : "—"]),
    cells(["事件客户端延迟 P95", run.latencies.length
      ? numberText([...run.latencies].sort((a, b) => a - b)[Math.ceil(run.latencies.length * 0.95) - 1], "ms")
        + " · " + run.latencies.length + " 条实时样本" : "待测"]),
    ...material.map(([name, value]) => cells([name, value])),
  ];
  const summary = table(["记录", "结果"], summaryRows, "未生成报告。", "运行报告摘要");
  const exportBar = exports.length ? '<div class="report-actions">' + exports.map(([label, value]) =>
    '<a class="button button-outline" download href="' + esc(artifactLink(value, run.id))
    + '">' + icon("file") + esc(label) + '</a>').join("") + '</div>' : empty("尚无可下载的运行档案。");
  const sampleFinal = sampleRows(snapshot).filter(sample => sample.group !== "W").map(sample => cells([
    sample.sample_id, numberText(sample.volume_uL ?? sample.target_volume_uL, "µL"),
    numberText(sample.liquid?.volume_uL, "µL"), sample.capState, locationText(sample.location, sample.dockId),
    stateText(sample.processState),
  ]));
  const results = table(["样品", "配制目标", "末次读回", "盖状态", "位置", "状态"], sampleFinal, "暂无样品。",
    "配制目标与读取状态");
  const frames = index.events ?? index.entries ?? index.index ?? [];
  const frameOptions = (Array.isArray(frames) ? frames : []).filter(event =>
    Number.isFinite(event.video_time_s ?? event.video_time) && Number.isSafeInteger(event.event_seq ?? event.seq)).map(event => {
    const seq = event.event_seq ?? event.seq;
    const time = event.video_time_s ?? event.video_time;
    return '<option value="' + esc(time) + '">#' + esc(seq) + ' · ' + esc(duration(time))
      + (event.fast_forward ?? event.clock_advance ? " · 时钟快进" : "") + '</option>';
  }).join("");
  const video = videos.length ? '<video class="report-video" id="report-video" controls preload="metadata" src="'
    + esc(artifactLink(videos[0][1], run.id)) + '"></video><div class="report-timeline"><label for="video-source">视角</label>'
    + '<select id="video-source">' + videos.map(([label, value]) =>
      '<option value="' + esc(artifactLink(value, run.id)) + '">' + esc(label) + '</option>').join("")
    + '</select>' + (frameOptions ? '<label for="video-event">定位事件</label><select id="video-event"><option value="">选择</option>'
      + frameOptions + '</select>' : "") + '</div>' : empty("暂无与本次运行匹配的录像。");
  const problems = errors.length ? table(["序号", "提交时间", "阶段", "事件", "对象", "证据摘要", "状态"],
    eventRows(errors.slice(-100).reverse()), "暂无异常。", "异常事件") : empty("暂无已记录异常。");
  return '<div class="stack">' + panel("报告摘要", summary + exportBar)
    + panel("配方与样品位置", results) + panel("录像与事件对齐", video) + panel("异常与拒绝", problems) + '</div>';
}
