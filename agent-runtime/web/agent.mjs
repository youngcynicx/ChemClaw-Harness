import { esc, processSlots } from './views.mjs';

const by = id => document.getElementById(id);
const base = '/api/agent';
const stages = {
  USER_REQUEST: '实验需求分析', REQUIREMENTS_RESOLVED: '已解析需求', PROTOCOL_COMPILED: '已编译协议',
  CAMPAIGN_PLANNED: '已生成调度计划', WORKSPACE_PLANNED: '已规划工位', PREFLIGHT_PASSED: '资源与工位预检通过',
  SIMULATION_RUNNING: 'MuJoCo 执行中', RESULTS_VERIFIED: '独立审计通过，生成录像中',
  RECORDING_RENDERED: '录像完成，正在归档', COMPLETED: '运行及交付完成',
};
const states = { queued: '排队', running: '处理中', planned: '已规划', completed: '已完成',
  failed: '失败', partial: '部分完成', unsupported: '未注册或超出支持范围', needs_input: '需要补充信息' };
const explanations = {
  unregistered_material: '实验材料尚未注册', frozen_recipe: '该配方或工艺条件已冻结',
  unsupported_sample_count: '请求的样品数不匹配已注册规模', unsupported_sequence: '该连续顺序尚未注册',
  specify_material: '请补充材料或协议名称', specify_scale: '请确认完整或缩小版',
  specify_sequence: '请补充实验顺序', real_execution_requested: '当前运行入口用于离线仿真',
  model_api_key_missing: '服务端未配置模型密钥', model_configuration_missing: '服务端未配置模型接入',
};
const artifacts = {
  'request.json': '实验需求', 'experiment_plan.json': '实验计划', 'compiled_protocols.json': '编译后协议',
  'agent_trace.jsonl': 'Agent 记录',
  'events.jsonl': '实验事件', 'samples.csv': '样品档案', 'inventory.csv': '库存',
  'audit.json': '独立审计', 'report.html': '实验报告', 'timeline_sync.json': '同步时间轴',
  'recordings/overview_clean.mp4': '全景录像', 'recordings/overhead_clean.mp4': '顶视录像',
  'recordings/web_feedback.mp4': 'Web 反馈录像',
};
let active = new URLSearchParams(location.search).get('run') || '';
let polling = false;
let profiles = [];

async function json(path, data) {
  const response = await fetch(base + path, data === undefined ? {} : {
    method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(data),
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || '请求失败');
  return result;
}

function notice(error) {
  by('error').textContent = error ? error.message : '';
  by('error').hidden = !error;
}

function render(data) {
  by('feedback').hidden = false;
  by('run-id').textContent = data.run_id;
  by('status').textContent = states[data.status] || data.status;
  by('status').dataset.tone = ['completed','planned'].includes(data.status) ? 'ok'
    : ['queued','running'].includes(data.status) ? 'pending' : 'failure';
  const progress = Object.entries(data.recordings_progress || {}).map(([name, state]) =>
    (artifacts['recordings/' + name + '.mp4'] || name) + ' ' + (state === 'encoded' ? '已编码' : '编码中'));
  by('phase').textContent = [explanations[data.reason] || data.reason || stages[data.stage] || data.stage,
    ...progress].join(' · ');
  by('plan').innerHTML = data.plan ? `
    <p>工位 <code>${esc(data.plan.workspace.layout_id)}</code> · 装配及资源预检通过</p>
    <ol>${data.plan.campaign.map(item => `<li>${esc(item.material)} · ${esc(item.profile)} ·
      ${item.steps} 步 · ${item.requirements.tips} 支枪头</li>`).join('')}</ol>
    <details><summary>模块与初始 Dock</summary>
    <ul>${Object.entries(data.plan.workspace.registered_modules).map(([id, m]) =>
      `<li>${esc(id)} · ${esc(m.location?.dock_id || '待定位')}</li>`).join('')}</ul></details>` : '';
  by('trace').innerHTML = data.trace.slice(-12).reverse().map(item => `<li><code>${esc(item.tool || item.stream
    || item.stage || item.kind)}</code> ${esc(item.status || item.reason || '')}</li>`).join('');
  by('members').innerHTML = data.simulation.members.map(member => `
    <div class="member">
      <h3>${esc(member.protocol_id)} · ${esc(member.phase || member.status)}</h3>
      <progress aria-label="已提交步骤" value="${member.progress.completed_steps}" max="${member.progress.total_steps}"></progress>
      <p>${member.progress.completed_steps} / ${member.progress.total_steps} 步 ·
      已归档 ${member.progress.samples_archived} / ${member.progress.samples_total}
      · 轨迹审计 ${member.verification?.passed ? '已通过' : '运行中逐步验证'}</p>
      <details><summary>样品、库存与设备</summary>
        <p>${member.samples.map(sample => esc(sample.id + ' · ' + sample.state)).join('，')}</p>
        <p>${Object.entries(member.stocks).map(([id, value]) => esc(id) + ' ' + value + ' µL').join('，')}</p>
        ${processSlots(member)}
      </details>
      <details><summary>当前模块与 Dock</summary>
        <p>${Object.entries(member.modules || {}).map(([id, module]) =>
          esc(id + ' · ' + (module.location?.dock_id || '搬运中'))).join('，')}</p>
      </details>
    </div>`).join('');
  const list = by('artifacts');
  list.replaceChildren();
  for (const name of data.artifacts) {
    const link = document.createElement('a');
    link.className = 'button button-outline';
    link.href = base + '/runs/' + data.run_id + '/files/' + name;
    link.textContent = artifacts[name] || '下载压缩包';
    if (name.endsWith('.zip')) link.download = name;
    list.append(link);
  }
}

function select(id) {
  active = id;
  if (!id) by('feedback').hidden = true;
  history.replaceState(null, '', id ? '?run=' + encodeURIComponent(id) : location.pathname);
  refresh();
}

async function refresh() {
  if (polling) return;
  polling = true;
  try {
    const {runs} = await json('/runs');
    by('runs').replaceChildren(new Option('选择运行', ''), ...runs.map(run =>
      new Option(run.run_id + ' · ' + (states[run.status] || run.status), run.run_id)));
    if (active) {
      const id = active;
      by('runs').value = id;
      const data = await json('/runs/' + encodeURIComponent(id));
      if (id === active) render(data);
    }
  } catch (error) { notice(error); }
  finally { polling = false; }
}

function showSelectedModel() {
  const result = profiles.find(profile => profile.profile === by('model-profile').value);
  by('model-status').textContent = result?.model ? result.model + ' · ' + result.provider
    + (result.credential_present ? ' · 已检测到密钥' : ' · 缺少密钥') : '待配置';
}

async function modelStatus() {
  ({profiles} = await json('/model'));
  by('model-profile').replaceChildren(...profiles.map(profile =>
    new Option(profile.profile === 'default' ? '默认配置' : profile.profile, profile.profile)));
  showSelectedModel();
}

by('model-profile').addEventListener('change', showSelectedModel);

by('runs').addEventListener('change', event => select(event.target.value));
by('request-form').addEventListener('submit', async event => {
  event.preventDefault();
  const button = event.submitter;
  button.disabled = true;
  notice(null);
  try {
    const run = await json('/runs', {request: by('request').value, action: button.value,
      model_profile: by('model-profile').value});
    select(run.run_id);
  } catch (error) { notice(error); }
  finally { button.disabled = false; }
});
by('model-test').addEventListener('click', async event => {
  const button = event.currentTarget;
  button.disabled = true;
  notice(null);
  try {
    await json('/model-test', {model_profile: by('model-profile').value});
    by('model-status').textContent = '模型连接测试通过';
  } catch (error) { notice(error); }
  finally { button.disabled = false; }
});

modelStatus().catch(notice);
refresh();
setInterval(refresh, 2200);
