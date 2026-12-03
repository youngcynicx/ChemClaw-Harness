import { duration, EventJournal, phaseText, stateText, terminal, timeText, tone } from "./model.mjs";
import {
  activityTable, activityView, armView, compileView, esc, fixtureView, icon, inventoryView,
  overviewMetrics, reportView, samplesView, workspaceView,
} from "./views.mjs";

const api = "/api/v2";
const titles = {
  overview: "运行概览", live: "实时画面", workspace: "空间布局", samples: "样品档案",
  inventory: "物料库存", activity: "事件记录", report: "运行报告",
};
const profileNames = { full: "完整流程 · 9 组", mini: "缩小版 · 3 组" };
const viewKeys = Object.keys(titles);
const $ = selector => document.querySelector(selector);
const launchForm = $("#launch-form");
const runPicker = $("#run-select");
const liveImage = $("#live-image");
const notice = $("#notice");
const state = {
  view: null, run: null, runs: [], capabilities: null, available: false, compiling: false,
  starting: false, startRequest: null, invalidSelection: null, camera: "overview", group: "all", selected: null, frameFetch: null,
};

function updateHTML(element, html) {
  if (element.dataset.rendered === html) return;
  element.innerHTML = html;
  element.dataset.rendered = html;
}

function setMessage(message = "") {
  notice.textContent = message;
  notice.hidden = !message;
}

function serverError(result, fallback) {
  for (const value of [result?.error?.message, result?.error?.reason, result?.message, result?.reason,
    result?.detail, result?.error]) {
    if (typeof value === "string" && value) return value;
  }
  return fallback;
}

async function responseJSON(path, options = {}) {
  const response = await fetch(api + path, { cache: "no-store", ...options });
  let result;
  try {
    result = await response.json();
  } catch {
    if (response.ok) throw new Error("服务返回的内容无法读取。");
  }
  if (!response.ok) {
    const error = new Error(serverError(result, "请求返回 HTTP " + response.status));
    error.status = response.status;
    throw error;
  }
  return result;
}

function formSelection() {
  return Object.fromEntries(new FormData(launchForm).entries());
}

function selectionKey() {
  return JSON.stringify(formSelection());
}

function storageRead(key) {
  try { return sessionStorage.getItem(key); } catch { return null; }
}

function storageWrite(key, value) {
  try {
    if (value === null) sessionStorage.removeItem(key);
    else sessionStorage.setItem(key, value);
  } catch {
    // Restricted browser storage still permits a server-validated idempotency key for each request.
  }
}

const retryKeys = new Map();

function actionKey(scope) {
  let key = retryKeys.get(scope) ?? storageRead("chemclaw.v03." + scope);
  if (!key) {
    key = crypto.randomUUID();
    storageWrite("chemclaw.v03." + scope, key);
  }
  retryKeys.set(scope, key);
  return key;
}

function clearKey(scope) {
  retryKeys.delete(scope);
  storageWrite("chemclaw.v03." + scope, null);
}

function post(path, payload, scope = null) {
  const headers = { "Content-Type": "application/json" };
  if (scope) headers["Idempotency-Key"] = actionKey(scope);
  return responseJSON(path, { method: "POST", headers, body: JSON.stringify(payload) })
    .then(result => {
      if (scope) clearKey(scope);
      return result;
    }).catch(error => {
      if (scope && error.status && error.status < 500) clearKey(scope);
      throw error;
    });
}

function fillSelect(select, entries, fallbackLabel, defaultValue) {
  const current = select.value;
  select.replaceChildren();
  for (const item of entries) {
    const id = typeof item === "string" ? item : item.id;
    const label = typeof item === "string" ? fallbackLabel[id] ?? id : item.label ?? item.name ?? fallbackLabel[id] ?? id;
    if (typeof id === "string") select.add(new Option(label, id));
  }
  const values = [...select.options].map(option => option.value);
  if (values.includes(current)) select.value = current;
  else if (values.includes(defaultValue)) select.value = defaultValue;
  select.disabled = !values.length;
}

function populateCapabilities() {
  const caps = state.capabilities;
  fillSelect(launchForm.elements.protocol_id, caps.protocols ?? [], { zif8_screen_v1: "ZIF-8 前驱体筛选" });
  fillSelect(launchForm.elements.layout_id, caps.layouts ?? [], {}, "grid");
  fillSelect(launchForm.elements.profile, caps.profiles ?? [], profileNames, "full");
}

function populateRuns() {
  runPicker.replaceChildren(new Option("选择运行", ""));
  for (const item of state.runs) {
    const id = item.run_id ?? item.id;
    if (!id) continue;
    runPicker.add(new Option(id + " · " + stateText(item.status), id));
  }
  if (state.run && ![...runPicker.options].some(option => option.value === state.run.id)) {
    runPicker.add(new Option(state.run.id, state.run.id));
  }
  runPicker.value = state.run?.id ?? "";
  runPicker.disabled = runPicker.options.length <= 1;
}

function renderConnection() {
  const run = state.run;
  const label = !state.available ? (state.capabilities ? "服务断开" : "等待服务")
    : !run ? "本机服务可用" : run.link === "settled" ? "已读取最终记录" : run.link === "live" ? "事件流已连接" : run.link === "polling" ? "轮询同步"
      : run.link === "disconnected" ? "事件流断开" : "连接事件流";
  const appearance = !state.available || run?.link === "disconnected" ? "failure"
    : !run || ["live", "settled"].includes(run.link) ? "ok" : "pending";
  $("#connection").dataset.tone = appearance;
  $("#connection span").textContent = label;
  $("#sidebar-connection").textContent = label;
  const warning = $("#stale");
  warning.hidden = !run?.snapshot || (state.available && ["live", "settled"].includes(run.link) && !run.refreshFailed);
  const detail = run?.link === "polling" ? "实时事件流重连中，页面通过事件接口补齐。" : "连接暂不可用，保留最后一次已读取的状态。";
  warning.textContent = warning.hidden ? "" : detail + " 最后同步 " + timeText(run.updatedAt);
}

function renderControls() {
  const snapshot = state.run?.snapshot;
  const status = snapshot?.status;
  const service = state.available && state.capabilities?.mode === "mujoco";
  const selection = formSelection();
  const enabled = service && !!selection.protocol_id && !!selection.layout_id && !!selection.profile;
  $("#check-run").disabled = !enabled || state.compiling || state.starting;
  $("#start-run").disabled = !enabled || state.starting || state.compiling || selectionKey() === state.invalidSelection;
  $("#run-status").hidden = !state.run;
  $("#run-id").textContent = state.run?.id ?? "";
  $("#run-state").dataset.tone = tone(status) === "neutral" && state.run && !snapshot ? "pending" : tone(status);
  $("#run-state span").textContent = state.run?.control?.sending
    ? state.run.control.action === "pause" ? "正在提交暂停" : "正在提交控制"
    : state.run?.control?.accepted && (snapshot?.last_event_seq ?? 0) <= state.run.control.startSeq
      ? "请求已接收"
      : !snapshot && state.run ? "读取状态" : stateText(status);
  const stage = snapshot?.current_step?.phase ?? snapshot?.phase_id ?? snapshot?.phase;
  const lastSeq = snapshot?.last_event_seq ?? state.run?.journal.events.at(-1)?.seq;
  $("#run-phase").textContent = [stage ? phaseText(stage) : "", lastSeq != null ? "#" + lastSeq : ""].filter(Boolean).join(" · ");
  const lock = !service || !snapshot || state.run?.refreshFailed || state.run?.link === "disconnected" || state.run?.control;
  $('[data-control="pause"]').disabled = !!lock || !["queued", "planning", "running", "waiting"].includes(status);
  $('[data-control="resume"]').disabled = !!lock || !["paused", "interrupted", "recovering"].includes(status);
  $('[data-control="stop"]').disabled = !!lock || !status || terminal.has(status) || status === "stop_requested";
}

function renderFrame() {
  const frame = state.run?.frame;
  const visible = frame?.camera === state.camera;
  liveImage.hidden = !visible;
  $("#frame-empty").hidden = !!visible;
  const fallback = $("#frame-empty strong");
  fallback.textContent = state.run ? "暂无该视角的画面" : "等待仿真画面";
  $("#frame-empty p").textContent = state.run ? "画面由本次运行的 MuJoCo 渲染服务提供。" : "启动或选择已有运行后查看。";
  const eventSeq = visible ? frame.seq : null;
  const clientTime = visible ? timeText(frame.wall ?? frame.receivedAt) : "—";
  const delay = eventSeq == null || state.run.snapshot?.last_event_seq == null
    ? 0 : Math.max(0, state.run.snapshot.last_event_seq - eventSeq);
  updateHTML($("#frame-meta"), '<span>帧 · ' + esc(clientTime) + '</span><span>事件 · '
    + esc(eventSeq == null ? "—" : "#" + eventSeq) + '</span>'
    + (visible && frame.sim != null ? '<span>模拟 · ' + esc(duration(frame.sim)) + '</span>' : "")
    + (delay ? '<span data-tone="pending">落后 ' + esc(delay) + ' 个事件</span>' : ""));
  updateHTML($("#arm-status"), armView(state.run?.snapshot));
}

function render() {
  const run = state.run;
  renderConnection();
  renderControls();
  if (state.view === "overview") updateHTML($("#overview-content"), overviewMetrics(run));
  if (state.view === "overview" || state.view === "live") renderFrame();
  if (state.view === "overview" || state.view === "workspace") {
    const { map, footer } = workspaceView(run, state.selected);
    updateHTML($("#workspace-map"), map);
    updateHTML($("#workspace-meta"), footer);
  }
  const details = $("#detail-content");
  if (state.view === "overview" || state.view === "samples") {
    const focused = document.activeElement;
    const restoreSampleFilter = focused?.id === "sample-filter";
    const restoreSample = focused?.dataset?.sample;
    updateHTML(details, samplesView(run, { group: state.group, selected: state.selected, overview: state.view === "overview" }));
    if (restoreSampleFilter) $("#sample-filter")?.focus({ preventScroll: true });
    if (restoreSample) [...details.querySelectorAll("[data-sample]")].find(button => button.dataset.sample === restoreSample)
      ?.focus({ preventScroll: true });
  } else if (state.view === "workspace") {
    updateHTML(details, fixtureView(run));
  } else if (state.view === "inventory") {
    updateHTML(details, inventoryView(run));
  } else if (state.view === "report") {
    updateHTML(details, reportView(run));
  } else if (state.view === "activity") {
    if (!$("#activity-table")) updateHTML(details, activityView());
    updateHTML($("#activity-table"), activityTable(run, $("#activity-filter").value, $("#activity-kind").value));
  } else {
    updateHTML(details, "");
  }
}

function setView(focus = false) {
  const candidate = location.hash.slice(1);
  if (candidate === "main") return;
  const next = viewKeys.includes(candidate) ? candidate : "overview";
  if (next !== state.view) {
    state.view = next;
    for (const link of document.querySelectorAll("[data-view]")) {
      if (link.dataset.view === next) link.setAttribute("aria-current", "page");
      else link.removeAttribute("aria-current");
    }
    $("#breadcrumb").textContent = titles[next];
    $("#page-title").textContent = titles[next];
    $("#overview-content").hidden = next !== "overview";
    $("#launch").hidden = next !== "overview";
    $("#monitor-grid").hidden = !["overview", "live", "workspace"].includes(next);
    $("#monitor-grid").dataset.view = next;
    $("#live-card").hidden = next === "workspace";
    $("#workspace-card").hidden = next === "live";
    if (focus) $("#main").focus({ preventScroll: true });
  }
  render();
  kickFrame();
  if (next === "report" && state.run) refreshArtifacts(state.run);
}

function runPath(run, suffix) {
  return "/runs/" + encodeURIComponent(run.id) + suffix;
}

function current(run) {
  return state.run === run;
}

function clearFrame(run) {
  if (run?.frame) URL.revokeObjectURL(run.frame.url);
  if (run) run.frame = null;
  liveImage.removeAttribute("src");
  liveImage.hidden = true;
}

function selectRun(id, remember = true) {
  if (id && state.run?.id === id) return;
  const previous = state.run;
  if (previous) {
    previous.stream?.close();
    clearTimeout(previous.refreshTimer);
    clearTimeout(previous.pollTimer);
  }
  clearFrame(previous);
  state.selected = null;
  state.run = id ? {
    id, journal: new EventJournal(), snapshot: null, workspace: null, stream: null, link: "connecting",
    updatedAt: null, latencies: [], liveFromSeq: null, request: null, refreshTimer: null,
  } : null;
  if (remember) storageWrite("chemclaw.v03.run", id || null);
  populateRuns();
  render();
  if (!state.run) return;
  const run = state.run;
  loadSnapshot(run);
  connectStream(run);
  pollEvents(run);
  kickFrame();
}

async function refreshRuns() {
  const result = await responseJSON("/runs");
  state.runs = result.runs ?? [];
  populateRuns();
}

async function connectService() {
  try {
    const caps = await responseJSON("/capabilities");
    if (caps.mode !== "mujoco") throw new Error("本机服务未报告 MuJoCo 模式。");
    state.capabilities = caps;
    state.available = true;
    populateCapabilities();
    await refreshRuns();
    const remembered = storageRead("chemclaw.v03.run");
    if (!state.run && state.runs.length) {
      const entry = state.runs.find(item => (item.run_id ?? item.id) === remembered) ?? state.runs[0];
      selectRun(entry.run_id ?? entry.id);
    }
  } catch (error) {
    state.available = false;
    if (!state.run) setMessage("无法读取本机仿真服务。 " + error.message);
  } finally {
    render();
  }
}

function scheduleSnapshot(run) {
  if (!current(run) || run.refreshTimer) return;
  run.refreshTimer = setTimeout(() => {
    run.refreshTimer = null;
    loadSnapshot(run);
  }, 140);
}

async function loadSnapshot(run) {
  if (!current(run) || run.request) return;
  let newer = false;
  run.request = responseJSON(runPath(run, "/snapshot"));
  try {
    const snapshot = await run.request;
    if (!current(run)) return;
    const last = run.snapshot?.last_event_seq ?? -1;
    if (snapshot.last_event_seq >= last) {
      newer = snapshot.last_event_seq > last || !run.workspace;
      run.snapshot = snapshot;
      run.updatedAt = Date.now();
      if (run.liveFromSeq == null) run.liveFromSeq = snapshot.last_event_seq;
      if (run.control?.accepted && snapshot.last_event_seq > run.control.startSeq) run.control = null;
    }
    run.refreshFailed = false;
    state.available = true;
    if (!settleTerminal(run) && !run.stream && !terminal.has(snapshot.status)) connectStream(run);
    if (newer) {
      refreshWorkspace(run, run.snapshot.last_event_seq);
      if (state.view === "report") refreshArtifacts(run);
    }
  } catch (error) {
    if (!current(run)) return;
    run.refreshFailed = true;
    if (!run.snapshot) setMessage("无法读取运行。 " + error.message);
  } finally {
    run.request = null;
    if (current(run)) {
      if (!run.refreshFailed && run.journal.cursor > (run.snapshot?.last_event_seq ?? 0)) scheduleSnapshot(run);
      render();
    }
  }
}

async function refreshWorkspace(run, requestedSeq) {
  if (run.workspaceRequest) return;
  run.workspaceRequest = true;
  try {
    const payload = await responseJSON(runPath(run, "/workspace"));
    if (!current(run)) return;
    const snapshot = run.snapshot;
    if (requestedSeq === snapshot?.last_event_seq || payload.world_revision === snapshot?.world_revision) {
      run.workspace = payload;
    } else {
      // Layout geometry is stable. Resolve sample positions from the current snapshot while a newer observation arrives.
      run.workspace = { ...payload, vial_positions_mm: null, planned_modules: null };
    }
  } catch {
    if (!run.workspace && current(run)) render();
  } finally {
    run.workspaceRequest = false;
    if (current(run)) {
      render();
      if (requestedSeq !== run.snapshot?.last_event_seq) refreshWorkspace(run, run.snapshot.last_event_seq);
    }
  }
}

function receive(run, events, isLive) {
  if (!current(run)) return;
  const now = Date.now();
  const before = run.journal.cursor;
  const added = run.journal.append(events);
  if (isLive && run.liveFromSeq != null) {
    for (const event of added) {
      const timestamp = Date.parse(event.wall_time_utc);
      const measured = now - timestamp;
      if (event.seq > run.liveFromSeq && timestamp >= run.openedAt && measured >= 0) run.latencies.push(measured);
    }
  }
  if (added.length) {
    scheduleSnapshot(run);
    if (!settleTerminal(run) && run.link !== "live") run.link = "polling";
    render();
  }
  if (run.journal.pending.size && before === run.journal.cursor) fetchEvents(run);
}

function settleTerminal(run) {
  const snapshot = run.snapshot;
  if (!snapshot || !terminal.has(snapshot.status) || run.journal.cursor !== snapshot.last_event_seq) return false;
  run.stream?.close();
  run.stream = null;
  run.link = "settled";
  return true;
}

function connectStream(run) {
  if (!current(run) || run.stream || typeof EventSource === "undefined") return;
  const source = new EventSource(api + runPath(run, "/stream?after_seq=" + run.journal.cursor));
  run.stream = source;
  source.onopen = () => {
    if (!current(run)) return;
    run.openedAt = Date.now();
    run.liveFromSeq = Math.max(run.liveFromSeq ?? 0, run.journal.cursor, run.snapshot?.last_event_seq ?? 0);
    run.link = "live";
    state.available = true;
    renderConnection();
    fetchEvents(run);
  };
  source.onmessage = payload => {
    if (!current(run)) return;
    try {
      const item = JSON.parse(payload.data);
      if (Number.isSafeInteger(item.seq)) receive(run, [item], true);
    } catch {
      fetchEvents(run);
    }
  };
  source.onerror = () => {
    if (!current(run)) return;
    if (!settleTerminal(run)) run.link = "disconnected";
    render();
    fetchEvents(run);
  };
}

async function fetchEvents(run) {
  if (!current(run) || run.polling) return;
  run.polling = true;
  try {
    const payload = await responseJSON(runPath(run, "/events?after_seq=" + run.journal.cursor));
    if (!current(run)) return;
    if (run.link !== "live") run.link = "polling";
    receive(run, payload.events ?? [], false);
    settleTerminal(run);
    state.available = true;
    if (run.refreshFailed || !run.snapshot || run.control?.accepted) scheduleSnapshot(run);
  } catch {
    if (current(run) && run.link !== "live") run.link = "disconnected";
  } finally {
    run.polling = false;
    if (current(run)) renderConnection();
  }
}

function pollEvents(run) {
  if (!current(run)) return;
  fetchEvents(run);
  run.pollTimer = setTimeout(() => pollEvents(run), ["live", "settled"].includes(run.link) ? 6000 : 2000);
}

async function refreshArtifacts(run) {
  if (run.artifactsRequest || !current(run)) return;
  run.artifactsRequest = true;
  try {
    const [report, video] = await Promise.allSettled([
      responseJSON(runPath(run, "/report")), responseJSON(runPath(run, "/video-index")),
    ]);
    if (!current(run)) return;
    if (report.status === "fulfilled") run.report = report.value;
    if (video.status === "fulfilled") run.videoIndex = video.value;
  } finally {
    run.artifactsRequest = false;
    if (current(run) && state.view === "report") render();
  }
}

let frameTimer = null;

function headerNumber(headers, name) {
  const value = headers.get(name);
  const number = value == null ? NaN : Number(value);
  return Number.isFinite(number) ? number : null;
}

function wantsFrame() {
  return state.run && !document.hidden && ["overview", "live"].includes(state.view);
}

function kickFrame(delay = 0) {
  clearTimeout(frameTimer);
  if (state.frameFetch || !wantsFrame()) return;
  frameTimer = setTimeout(fetchFrame, delay);
}

async function fetchFrame() {
  if (state.frameFetch || !wantsFrame()) return;
  const run = state.run;
  const camera = state.camera;
  const controller = new AbortController();
  state.frameFetch = controller;
  const timeout = setTimeout(() => controller.abort(), 5000);
  const start = performance.now();
  try {
    const response = await fetch(api + runPath(run, "/frame?camera=" + camera), {
      cache: "no-store", signal: controller.signal,
    });
    if (!response.ok || !response.headers.get("content-type")?.startsWith("image/")) return;
    const image = await response.blob();
    if (!current(run) || camera !== state.camera) return;
    const url = URL.createObjectURL(image);
    const previous = run.frame?.url;
    liveImage.src = url;
    run.frame = {
      url, camera, receivedAt: Date.now(), seq: headerNumber(response.headers, "X-Event-Seq"),
      sim: headerNumber(response.headers, "X-Sim-Time"), wall: response.headers.get("X-Frame-Time"),
    };
    if (previous) URL.revokeObjectURL(previous);
    renderFrame();
  } catch {
    // The last frame remains visible with its original timestamp.
  } finally {
    clearTimeout(timeout);
    state.frameFetch = null;
    const running = ["planning", "running", "recovering"].includes(state.run?.snapshot?.status);
    const changed = !current(run) || camera !== state.camera;
    kickFrame(changed ? 0 : running && run.frame ? Math.max(20, 100 - (performance.now() - start)) : 850);
  }
}

async function runPreflight() {
  state.compiling = true;
  const selection = formSelection();
  const key = JSON.stringify(selection);
  setMessage();
  renderControls();
  const disclosure = $("#compile-details");
  try {
    const result = await post("/protocols/compile", selection);
    if (selectionKey() !== key) return;
    if (result.valid === false || result.status === "rejected") throw new Error(serverError(result, "编译器拒绝了本次配方。"));
    $("#compile-summary").textContent = "配方与资源预检";
    updateHTML($("#compile-content"), compileView(result.plan ?? result));
    disclosure.hidden = false;
    disclosure.open = true;
    state.invalidSelection = null;
  } catch (error) {
    if (selectionKey() !== key) return;
    disclosure.hidden = true;
    if (error.status && error.status < 500) state.invalidSelection = key;
    setMessage("预检失败。 " + error.message);
  } finally {
    state.compiling = false;
    renderControls();
  }
}

async function startRun(event) {
  event.preventDefault();
  if ($("#start-run").disabled) return;
  state.starting = true;
  const selection = formSelection();
  const identity = JSON.stringify(selection);
  if (state.startRequest?.identity !== identity) {
    state.startRequest = { identity, key: "start." + crypto.randomUUID() };
  }
  setMessage();
  renderControls();
  try {
    const result = await post("/runs", selection, state.startRequest.key);
    const id = result.run_id ?? result.run?.run_id ?? result.id;
    if (!id) throw new Error("服务未返回运行 ID。");
    state.startRequest = null;
    selectRun(id);
    await refreshRuns();
  } catch (error) {
    if (error.status >= 400 && error.status < 500) state.startRequest = null;
    setMessage("启动请求未完成。 " + error.message);
  } finally {
    state.starting = false;
    renderControls();
  }
}

async function controlRun(action) {
  const run = state.run;
  if (!run || run.control) return;
  const startSeq = run.snapshot?.last_event_seq ?? 0;
  run.control = { action, startSeq, sending: true };
  setMessage();
  renderControls();
  try {
    await post(runPath(run, "/control"), { action }, "control." + run.id + "." + action + "." + startSeq);
    if (!current(run)) return;
    run.control = (run.snapshot?.last_event_seq ?? 0) > startSeq ? null
      : { action, startSeq, accepted: true };
    loadSnapshot(run);
    fetchEvents(run);
  } catch (error) {
    if (!current(run)) return;
    run.control = null;
    setMessage("控制请求未完成。 " + error.message);
  } finally {
    if (current(run)) renderControls();
  }
}

function selectSample(id, fromMap) {
  if (!id) return;
  state.selected = id;
  if (state.group !== "all" && state.group !== id[0]) state.group = "all";
  if (fromMap && state.view === "workspace") location.hash = "samples";
  else render();
}

for (const element of document.querySelectorAll("[data-icon]")) {
  element.innerHTML = icon(element.dataset.icon);
}

window.addEventListener("hashchange", () => setView(true));
window.addEventListener("online", () => connectService());
window.addEventListener("offline", () => {
  state.available = false;
  if (state.run) state.run.link = "disconnected";
  render();
});
document.addEventListener("visibilitychange", () => {
  if (document.hidden) state.frameFetch?.abort();
  else {
    kickFrame();
    if (state.run) fetchEvents(state.run);
  }
});

$("#check-run").addEventListener("click", runPreflight);
launchForm.addEventListener("submit", startRun);
launchForm.addEventListener("change", () => {
  $("#compile-details").hidden = true;
  state.invalidSelection = null;
  setMessage();
  renderControls();
});
runPicker.addEventListener("change", () => {
  setMessage();
  selectRun(runPicker.value);
});
document.addEventListener("click", event => {
  const target = event.target.closest("button, [data-map-sample]");
  if (!target || target.disabled) return;
  if (target.dataset.control) controlRun(target.dataset.control);
  if (target.dataset.camera && target.dataset.camera !== state.camera) {
    state.camera = target.dataset.camera;
    for (const button of document.querySelectorAll("[data-camera]")) {
      button.setAttribute("aria-pressed", String(button === target));
    }
    state.frameFetch?.abort();
    renderFrame();
    kickFrame();
  }
  if (target.dataset.sample) selectSample(target.dataset.sample, false);
  if (target.dataset.mapSample) selectSample(target.dataset.mapSample, true);
  if (target.dataset.locate) {
    state.selected = target.dataset.locate;
    location.hash = "workspace";
  }
});
document.addEventListener("keydown", event => {
  if (event.target.dataset.mapSample && ["Enter", " "].includes(event.key)) {
    event.preventDefault();
    selectSample(event.target.dataset.mapSample, true);
  }
});
document.addEventListener("change", event => {
  if (event.target.id === "sample-filter") {
    state.group = event.target.value;
    render();
  }
  if (event.target.id === "activity-kind") render();
  if (event.target.id === "video-source" && $("#report-video")) $("#report-video").src = event.target.value;
  if (event.target.id === "video-event" && event.target.value && $("#report-video")) {
    const time = Number(event.target.value);
    if (Number.isFinite(time)) $("#report-video").currentTime = time;
  }
});
document.addEventListener("input", event => {
  if (event.target.id === "activity-filter") render();
});
window.addEventListener("pagehide", event => {
  if (event.persisted) return;
  state.run?.stream?.close();
  state.frameFetch?.abort();
  clearFrame(state.run);
});

setView();
connectService();
setInterval(() => {
  if (!state.available || !state.run) connectService();
  else if (state.view === "report") refreshArtifacts(state.run);
}, 5000);
