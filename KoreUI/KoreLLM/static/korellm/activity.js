import { initServiceShell, initDialogHost, kcuiConfirm, KCUI_POLL_MS } from '/ui-elements/assets/js/chrome.js';

initServiceShell({
  currentService: 'korellm',
  urls: window.__koreSuiteUrls || {},
  appBarOptions: { brandLabel: 'KoreLLM', overline: 'Inference' },
});
initDialogHost();

const $ = id => document.getElementById(id);
const number = value => value.toLocaleString();
const percent = value => `${value * 100}%`;
const clock = new Intl.DateTimeFormat(undefined, { timeStyle: 'medium' });
const minute = new Intl.DateTimeFormat(undefined, { hour: '2-digit', minute: '2-digit' });
const date = new Intl.DateTimeFormat(undefined, { month: 'short', day: 'numeric' });
const stamp = seconds => `${date.format(seconds * 1000)} ${clock.format(seconds * 1000)}`;
function duration(seconds) {
  if (seconds >= 3600) return `${Math.floor(seconds / 3600)}h ${Math.floor(seconds / 60) % 60}m`;
  if (seconds >= 60) return `${Math.floor(seconds / 60)}m ${Math.floor(seconds % 60)}s`;
  return seconds > 0 && seconds < 0.1 ? '<0.1s' : `${seconds.toFixed(1)}s`;
}
const tokens = row => (row.input_tokens || 0) + (row.output_tokens || 0);

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text != null) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function message(id, text) {
  $(id).textContent = text;
  $(id).hidden = !text;
}

async function api(path, method = 'GET', body) {
  const response = await fetch(`/api/${path}`, {
    method, cache: 'no-store', signal: AbortSignal.timeout(method === 'GET' ? 15000 : 310000),
    ...(body && { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }),
  });
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    const detail = data.error?.message || data.detail || data.error;
    throw new Error(typeof detail === 'string' ? detail : `Request failed (${response.status})`);
  }
  if (method === 'GET') return response.json();
}

async function confirm(title, detail, confirmLabel) {
  // Escape must never reuse the previous result of the shared dialog.
  $('kcui-confirm-dialog').returnValue = '';
  return kcuiConfirm(title, detail, { confirmLabel });
}

let snapshot;
let inspected = null;

function inspect(index) {
  const tip = $('tooltip');
  $('bars').children[inspected]?.classList.remove('selected');
  if (index == null || !snapshot) {
    inspected = null;
    tip.hidden = true;
    return;
  }
  const { start, width, load, waiting, demand } = snapshot;
  inspected = Math.max(0, Math.min(index, load.length - 1));
  $('bars').children[inspected].classList.add('selected');
  const time = start + width * inspected;
  tip.textContent = `${stamp(time)} – ${clock.format((time + width) * 1000)}\nActive  ${load[inspected].toFixed(2)}  ·  Waiting  ${waiting[inspected].toFixed(2)}\nTotal demand  ${demand[inspected].toFixed(2)}`;
  tip.hidden = false;
  const x = $('plot').clientWidth * (inspected + 0.5) / load.length;
  tip.style.left = `${Math.max(0, Math.min(x - tip.offsetWidth / 2, $('plot').clientWidth - tip.offsetWidth))}px`;
}

$('plot').onpointermove = event => {
  const rect = $('plot').getBoundingClientRect();
  if (snapshot) inspect(Math.floor((event.clientX - rect.left) / rect.width * snapshot.load.length));
};
$('plot').onpointerleave = $('plot').onblur = () => inspect(null);
$('plot').onkeydown = event => {
  if (!snapshot) return;
  if (event.key === 'Escape') inspect(null);
  if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') {
    event.preventDefault();
    inspect(inspected == null ? snapshot.load.length - 1 : inspected + (event.key === 'ArrowLeft' ? -1 : 1));
  }
};

function graph({ load, waiting, demand, start, width }) {
  const ceiling = Math.max(2, Math.ceil(Math.max(...demand)));
  const step = Math.ceil(ceiling / 5);
  $('grid').replaceChildren();
  const ticks = new Set([0, 1, ceiling]);
  for (let tick = step; tick < ceiling - step / 2; tick += step) ticks.add(tick);
  for (const tick of ticks) {
    const line = element('div', tick, tick === 1 ? 'threshold' : '');
    if (ceiling > 10 && tick === 0) line.textContent = '';
    line.style.bottom = percent(tick / ceiling);
    $('grid').append(line);
  }
  $('bars').replaceChildren(...load.map((value, index) => {
    const bin = element('div');
    for (const [amount, tone] of [[value, 'running'], [waiting[index], 'queued']]) {
      if (amount <= 0) continue;
      const bar = element('i', null, tone);
      bar.style.height = percent(amount / ceiling);
      bin.append(bar);
    }
    return bin;
  }));
  const intervals = width === 3600 ? 7 : 8;
  $('axis').replaceChildren(...Array.from({ length: intervals + 1 }, (_, i) => {
    const t = (start + width * load.length * i / intervals) * 1000;
    return element('span', width >= 3600 ? date.format(t) : minute.format(t));
  }));
  const interval = width < 60 ? `${width}s` : width === 3600 ? '1h' : `${width / 60}m`;
  $('description').textContent = `Average requests per ${interval} interval · local time. Only the last interval is still accumulating. The dashed line marks one fully occupied slot. Demand = active + waiting.`;
  inspect(inspected);
}

function table(id, headings, rows, empty) {
  if (!rows.length) {
    $(id).replaceChildren(element('div', empty, 'kcui-empty-state'));
    return;
  }
  const table = element('table', null, 'kcui-table kcui-table--dense kcui-table--sticky-head');
  const header = table.createTHead().insertRow();
  for (const heading of headings) header.append(element('th', heading));
  const body = table.createTBody();
  for (const values of rows) {
    const row = body.insertRow();
    values.forEach((value, i) => {
      const cell = row.insertCell();
      cell.dataset.label = headings[i];
      cell.append(value);
    });
  }
  $(id).replaceChildren(table);
}

function identity(row) {
  const label = element('div', row.source, 'identity');
  label.append(element('div', [row.job, row.kind, row.model].filter(Boolean).join(' · '), 'note'));
  return label;
}

function timeline(row, { start, now, end, queued, began }) {
  const track = element('div', null, 'track');
  track.title = `Queued ${stamp(queued)}${began == null ? '' : ` · Started ${stamp(began)}`} · ${row.ended ? `Ended ${stamp(end)}` : row.status}`;
  const spans = [[queued, began ?? end, 'queued']];
  if (began != null) spans.push([began, end, 'running']);
  for (const [left, right, tone] of spans) {
    if (right < start || left === right) continue;
    const bar = element('i', null, tone);
    bar.style.left = `min(${percent(Math.max(0, left - start) / (now - start))}, 100% - 2px)`;
    bar.style.width = percent(Math.max(0, right - Math.max(start, left)) / (now - start));
    track.append(bar);
  }
  return track;
}

const detail = $('call-detail');
const log = $('call-log');
let selectedCall;

function clearLog() {
  log.hidden = true;
  log.textContent = '';
}

async function refreshLog() {
  const call = selectedCall;
  if (!detail.open || call.loading) return;
  call.loading = true;
  $('call-refresh').disabled = true;
  if (log.hidden) message('call-message', 'Loading call log…');
  try {
    const response = await fetch(`/api/calls/${call.id}`, {
      cache: 'no-store', signal: AbortSignal.any([call.controller.signal, AbortSignal.timeout(15000)]),
    });
    if (call !== selectedCall || !detail.open) return;
    if (response.status === 404) {
      call.active = false;
      clearLog();
      message('call-message', 'No log available. Older calls may predate logging.');
      return;
    }
    if (!response.ok) throw new Error();
    const data = await response.json();
    if (call !== selectedCall || !detail.open) return;
    if (data.id !== call.id || typeof data.log !== 'string' || typeof data.status !== 'string') throw new Error();
    call.active = ['running', 'waiting'].includes(data.status);
    message('call-message', call.active ? `${data.status} · Refreshing automatically` : data.status);
    if (log.textContent !== data.log) log.textContent = data.log;
    log.hidden = false;
  } catch {
    if (call !== selectedCall || !detail.open) return;
    message('call-message', log.hidden ? 'Could not load this log. Try Refresh.' : 'Refresh failed. Showing the last available log.');
  } finally {
    call.loading = false;
    if (call === selectedCall) $('call-refresh').disabled = false;
  }
}

function logButton(id) {
  const button = element('button', 'View log', 'kcui-btn');
  button.id = `call-${id}`;
  button.setAttribute('aria-label', `View log for call #${id}`);
  button.setAttribute('aria-haspopup', 'dialog');
  button.onclick = () => {
    selectedCall?.controller.abort();
    selectedCall = { id, controller: new AbortController() };
    clearLog();
    $('call-title').textContent = `Call #${id}`;
    detail.showModal();
    refreshLog();
  };
  return button;
}

$('call-refresh').onclick = refreshLog;
detail.onclose = () => {
  if (detail.open) return;
  selectedCall.controller.abort();
  // Activity polling may have replaced the original trigger.
  $(`call-${selectedCall.id}`)?.focus({ preventScroll: true });
  selectedCall = null;
  clearLog();
  message('call-message', '');
};

function history({ calls, count, start, now, sources }) {
  const focused = $('calls').contains(document.activeElement) && document.activeElement.id;
  const totals = new Map();
  const rows = calls.map(row => {
    const end = row.ended ?? now;
    const queued = row.queued ?? row.started;
    const began = ['waiting', 'cancelled', 'expired'].includes(row.status) ? null : row.started;
    if (!sources) {
      const source = totals.get(row.source) || { source: row.source, count: 0, tokens: 0, seconds: 0 };
      source.count++;
      source.tokens += tokens(row);
      if (began != null) source.seconds += end - Math.max(began, start);
      totals.set(row.source, source);
    }
    const failed = ['failed', 'interrupted', 'expired'].includes(row.status);
    return [stamp(queued), identity(row), timeline(row, { start, now, end, queued, began }),
      duration((began ?? end) - queued), began == null ? '—' : duration(end - began),
      element('span', row.status, failed ? 'failed' : ''), `${row.input_tokens ?? '—'} / ${row.output_tokens ?? '—'}`,
      logButton(row.id)];
  });
  $('period').textContent = `${stamp(start)} → ${stamp(now)} · ${calls.length} of ${number(count)} calls`;
  $('coverage').textContent = !sources && count > calls.length ? `Latest ${calls.length} calls` : 'Selected range';
  table('calls', ['Queued', 'Source / job / model', 'Timeline', 'Wait', 'Run', 'Status', 'Tokens in / out', 'Log'], rows, 'No calls in this range.');
  if (focused) $(focused)?.focus({ preventScroll: true });
  table('sources', ['Source', 'Calls', 'Busy time', 'Tokens'],
    (sources ?? [...totals.values()]).sort((a, b) => b.seconds - a.seconds).map(data =>
      [data.source, number(data.count), duration(data.seconds), number(data.tokens)]), 'No sources in this range.');
}

function queue({ paused, active, queue, now }) {
  $('state').textContent = paused ? 'P3–4 paused' : 'P3–4 enabled';
  $('state').className = paused ? 'queued' : 'running';
  $('pause').textContent = paused ? 'Resume background' : 'Pause background';
  $('pause').disabled = false;
  const focused = document.activeElement.dataset.cancel;
  const rows = [...active, ...queue].map((row, index) => {
    const waiting = index >= active.length;
    const action = element('button', 'Cancel', 'kcui-btn kcui-btn-danger');
    action.dataset.cancel = row.id;
    action.onclick = () => changeQueue('Cancel request', `Remove #${row.id} from ${row.source} from the queue?`, `queue/${row.id}`, 'DELETE');
    return [identity(row), `P${row.priority}`, element('span', waiting ? 'Waiting' : 'Active', waiting ? 'queued' : 'running'),
      duration(now - row.started), waiting ? action : ''];
  });
  table('queue', ['Source / job / model', 'Priority', 'State', 'Elapsed', ''], rows, 'No active or waiting requests.');
  if (focused) $('queue').querySelector(`[data-cancel="${focused}"]`)?.focus({ preventScroll: true });
}

function render(data) {
  const { provider, models, today, active, queue: waiting, concurrency } = data;
  const decision = provider === 'ollama' ? models.decision || 'Not configured' : 'Unavailable';
  $('provider').textContent = `${provider} defaults · Chat: ${models.chat || 'Not configured'} · Decision: ${decision}`;
  if (provider !== 'ollama' && lastResident !== null) {
    residentPoll = null;
    showResident(null);
    if (!$('inventory').hidden) renderInventory();
  }
  message('pending-model', models.pending_chat ? `Saved: ${models.pending_chat}. Waiting for active prompts to finish.` : '');
  $('active').textContent = `${active.length} / ${concurrency}`;
  $('waiting').textContent = number(waiting.length);
  for (const id of ['count', 'failed', 'tokens']) $(id).textContent = number(data[id]);
  $('failed').classList.toggle('failed', data.failed > 0);
  $('today-tokens').textContent = number(today.tokens);
  $('today-calls').textContent = number(today.calls);
  $('utilisation').textContent = `${(today.utilisation * 100).toFixed(1)}%`;
  graph(data);
  history(data);
  table('research', ['Mode', 'Completed', 'Tools/run', 'Tokens/run', 'Time/run', 'Sources read/run', 'Failed searches', 'Empty searches', 'Coverage'],
    (data.research || []).map(row => [
      row.mode === 'research' ? 'Multi-query' : 'Lookup', `${row.completed} / ${row.runs}`,
      row.tools?.toFixed(1) ?? '-', row.tokens == null ? '-' : number(Math.round(row.tokens)),
      row.seconds == null ? '-' : duration(row.seconds), row.sources?.toFixed(1) ?? '-',
      `${row.failed} / ${row.searches}`, number(row.empty),
      row.questions ? `${row.covered} / ${row.questions}` : '-',
    ]), 'No KoreAgent research runs in this range.');
  queue(data);
  message('warning', data.warning);
  $('updated').textContent = `Updated ${clock.format(data.now * 1000)}`;
}

let pending;
let changingQueue = false;
async function refresh() {
  const id = pending = Symbol();
  const range = $('range').value;
  try {
    const data = await api(`activity?seconds=${range}`);
    if (id !== pending) return;
    snapshot = data;
    render(data);
    message('error', '');
  } catch (error) {
    if (id !== pending) return;
    message('error', `Activity unavailable: ${error.message}. ${snapshot ? 'Showing the last successful snapshot.' : 'Retrying…'}`);
    if (snapshot) $('range').value = snapshot.width * snapshot.load.length;
    $('pause').disabled = true;
    $('queue').querySelectorAll('button').forEach(button => { button.disabled = true; });
  } finally {
    if (id === pending) pending = null;
  }
}

async function changeQueue(label, detail, path, method, body) {
  if (changingQueue || !await confirm(label, detail, label)) return;
  changingQueue = true;
  $('pause').disabled = true;
  $('queue').inert = true;
  message('queue-message', '');
  try {
    await api(path, method, body);
  } catch (error) {
    message('queue-message', error.message);
  } finally {
    changingQueue = false;
    $('queue').inert = false;
    refresh();
  }
}

$('pause').onclick = () => {
  const paused = !snapshot.paused;
  changeQueue($('pause').textContent, paused ? 'Pause priority 3 and 4 requests? Active calls and priorities 1 and 2 will continue.' : 'Resume processing priority 3 and 4 requests?', 'queue/pause', 'POST', { paused });
};
const rangeKey = 'korellm.activity.seconds';
const rangeSelect = $('range');
try {
  const saved = localStorage.getItem(rangeKey);
  if ([...rangeSelect.options].some(option => option.value === saved)) rangeSelect.value = saved;
} catch (error) {
  console.warn('Could not restore the KoreLLM time range.', error);
}
rangeSelect.onchange = () => {
  try {
    localStorage.setItem(rangeKey, rangeSelect.value);
  } catch (error) {
    console.warn('Could not save the KoreLLM time range.', error);
  }
  inspect(null);
  refresh();
};
$('refresh').onclick = () => { refresh(); refreshResident(); };
const poll = () => {
  if (document.hidden) return;
  if (!pending && !changingQueue) refresh();
  refreshResident();
  if (selectedCall?.active) refreshLog();
};
document.addEventListener('visibilitychange', poll);
setInterval(poll, KCUI_POLL_MS);
refresh();

const form = $('config');
const chatModel = form.elements.chat_model;
const decisionModel = form.elements.decision_model;
let saved = {};
let installed = [];
let lastResident;
let residentPoll;

async function manage(area, action) {
  $('management').inert = true;
  const feedback = $(`${area}-message`);
  feedback.className = 'note';
  message(feedback.id, 'Working…');
  try {
    message(feedback.id, await action());
  } catch (error) {
    feedback.className = 'failed';
    message(feedback.id, error.message);
  } finally {
    $('management').inert = false;
  }
}

function modelOptions(select, names, value) {
  const options = names.map(name => new Option(name, name));
  if (value && !names.includes(value)) options.unshift(new Option(value, value));
  if (!select.required || !value) {
    const empty = new Option(select.required ? 'Select a model' : 'Not configured', '');
    empty.disabled = select.required;
    options.unshift(empty);
  }
  select.replaceChildren(...options);
  select.value = value;
}

async function settings() {
  saved = await api('config');
  modelOptions(chatModel, [], saved.chat_model);
  modelOptions(decisionModel, [], saved.decision_model);
  for (const name of new FormData(form).keys()) form.elements[name].value = saved[name] ?? '';
  form.hidden = false;
  $('inventory').hidden = true;
  $('list').textContent = 'List models';
  message('models-message', '');
  await loadModels();
}

chatModel.onchange = () => manage('config', async () => {
  const model = chatModel.value;
  try {
    await api('config', 'PATCH', { chat_model: model });
    saved.chat_model = model;
    refresh();
    return 'Default chat model saved.';
  } catch (error) {
    chatModel.value = saved.chat_model;
    throw error;
  }
});

$('reload-config').onclick = () => manage('config', settings);
form.onsubmit = async event => {
  event.preventDefault();
  const changes = {};
  for (const [name, raw] of new FormData(form)) {
    const value = name === 'concurrency' || form.elements[name].type === 'number' ? Number(raw) : raw.trim();
    if (value !== (saved[name] ?? '')) changes[name] = value;
  }
  if (!Object.keys(changes).length) return message('config-message', 'No changes to save.');
  const summary = Object.entries(changes).map(([key, value]) => `${key.replace('_', ' ')}: ${value || '(empty)'}`).join(' · ');
  if (!await confirm('Change suite inference settings?', summary, 'Save changes')) return;
  manage('config', async () => {
    await api('config', 'PATCH', changes);
    refresh();
    await settings();
    return 'Settings saved.';
  });
};

async function loadModels() {
  // Explicit management actions supersede an older background snapshot.
  residentPoll = null;
  const { models, resident } = await api('models').catch(error => {
    if (saved.provider === 'ollama') residentUnavailable(error);
    throw error;
  });
  installed = models;
  const names = [...new Set([...models, ...resident])];
  modelOptions(chatModel, names, saved.chat_model);
  modelOptions(decisionModel, names, decisionModel.value);
  showResident(saved.provider === 'ollama' ? resident : null);
}

function showResident(resident) {
  lastResident = resident;
  message('resident', resident === null ? '' : `Loaded now: ${resident.join(' · ') || 'None'}`);
  $('inventory').inert = false;
}

function residentUnavailable(error) {
  lastResident = undefined;
  message('resident', `Loaded models unavailable: ${error.message}`);
  $('inventory').inert = true;
  if (!$('inventory').hidden) {
    table('inventory', [], [], 'Loaded model status unavailable. Retrying…');
  }
}

async function refreshResident() {
  if (residentPoll || $('management').inert || snapshot?.provider !== 'ollama') return;
  const id = residentPoll = Symbol();
  try {
    const { resident } = await api('models/resident');
    if (id !== residentPoll || $('management').inert) return;
    // Avoid rebuilding controls under the pointer or resetting unsaved edits.
    if (JSON.stringify(resident) === JSON.stringify(lastResident)) return;
    showResident(resident);
    if (!$('inventory').hidden) renderInventory();
  } catch (error) {
    if (id !== residentPoll || $('management').inert) return;
    residentUnavailable(error);
  } finally {
    if (id === residentPoll) residentPoll = null;
  }
}

async function inventory() {
  await loadModels();
  renderInventory();
}

function renderInventory() {
  const resident = lastResident ?? [];
  const names = [...new Set([...installed, ...resident])];
  const rows = names.map(name => {
    if (lastResident === null) return [name, 'Available', 'Ollama only'];
    const loaded = resident.includes(name);
    const verb = loaded ? 'Unload' : 'Preload';
    const button = element('button', verb, 'kcui-btn');
    button.onclick = async () => {
      if (!await confirm(`${verb} model?`, `${verb} ${name} on the suite provider?`, verb)) return;
      manage('models', async () => {
        await api(`models/${verb.toLowerCase()}`, 'POST', { model: name });
        await inventory();
      });
    };
    return [name, loaded ? 'Loaded' : 'Available', button];
  });
  table('inventory', ['Model', 'State', ''], rows, 'No models reported by the provider.');
  $('inventory').hidden = false;
  $('list').textContent = 'Refresh models';
}

$('list').onclick = () => manage('models', inventory);
manage('config', settings);
