import { EditHistory, arrange, showChecks, showMatches, showTimeline } from './editor.js';
import { initServiceShell, kcuiConfirm } from '/ui-elements/assets/js/chrome.js';
import { initWorkspaceLayouts } from '/ui-elements/assets/js/workspace.js';
import { stepNumberInput } from '/ui-elements/assets/js/steppers.js';
import { svgIconMask } from '/ui-elements/assets/js/svgicons.js';

const state = { network: null, selectedNodeId: null, pendingOutput: null, run: null, edits: {}, dragging: null };
const $ = (selector) => document.querySelector(selector);
const graphStage = $('#graph-stage');
const nodeLayer  = $('#nodes');
const edgeLayer  = $('#edges');
const TEMPLATE_RE = /\{([A-Za-z0-9_-]+)\}/g;
const BLOCK_HELP = {
  python: 'Available: inputs, outputs, NoValue (None), top-level return to stop early, api_get, api_post, trigger(exit) (activate a named exit and wait for its linked flow; set outputs before calling it; raises if that flow fails), llm, llm_result, decide, judge, json, math, re. Safe stdlib imports (datetime, time, collections, itertools, csv, random, hashlib, base64, ...). Files (cwd and root = datauser folder): open, read_text, write_text, append_text, read_json, write_json, exists, list_files, delete_file.',
  agent2: 'Connect a task to the prompt input. Use {prompt} alone or combine it with other {input_name} values. Outputs include response, prompt, session_id, run_id, completion_tokens and elapsed_ms. Slash commands are disabled.',
  llm: 'Use {input_name} placeholders in the prompt. Inputs are merged into the prompt, and this block can output response, prompt, model, prompt_tokens, completion_tokens, and tokens_per_second.',
  judge: 'Use {input_name} placeholders in the question. All inputs are sent to System One as the decision state, and this block can output verdict, probability, threshold, question, and model.',
};

initServiceShell({
  currentService: 'koreagentnetwork',
  urls:           window.__koreSuiteUrls || {},
  path:           window.location.pathname,
  section:        'network',
  shellMeta:      { network: { brandLabel: 'KoreAgentNetwork', overline: 'Visual Processing' } },
  shellTabs:      [{ key: 'network', label: 'Network editor', href: '/ui' }],
});

function id() { return `node_${crypto.randomUUID().replaceAll('-', '').slice(0, 10)}`; }
function escapeHtml(value) { const el = document.createElement('span'); el.textContent = String(value); return el.innerHTML; }
function currentNode() { return state.network?.nodes.find((node) => node.id === state.selectedNodeId) || null; }
const EXIT_ROW = 20;
function nodeHeight(node) { return 69 + Math.max(node.inputs.length, node.outputs.length, 1) * 20 + (node.exits?.length || 0) * EXIT_ROW; }
// Centre a new node in the visible part of the diagram, nudging it clear of any node already there.
function placeInView(node) {
  let x = Math.round((graphStage.scrollLeft + graphStage.clientWidth / 2) / zoom - 110);
  let y = Math.round((graphStage.scrollTop + graphStage.clientHeight / 2) / zoom - nodeHeight(node) / 2);
  x = Math.max(10, x); y = Math.max(10, y);
  while (state.network.nodes.some((n) => Math.abs(n.position.x - x) < 20 && Math.abs(n.position.y - y) < 20)) { x += 30; y += 30; }
  node.position = { x, y };
}
function defaultNode(kind = 'python', index = 0) {
  const nodeId = id();
  const base = {
    id: nodeId,
    kind,
    config: {},
    position: { x: 60 + (index % 4) * 280, y: 70 + Math.floor(index / 4) * 230 },
  };
  if (kind === 'agent2' || kind === 'llm') {
    return {
      ...base,
      label:   kind === 'agent2' ? 'Agent2 task' : 'Prompt model',
      inputs:  [{ name: 'prompt' }],
      outputs: [{ name: 'response' }],
      code:    '',
      config:  { prompt_template: '{prompt}', model: '' },
    };
  }
  if (kind === 'judge') {
    return {
      ...base,
      label: 'Decide response',
      inputs: [{ name: 'prompt' }, { name: 'response' }],
      outputs: [{ name: 'verdict' }, { name: 'probability' }],
      code: '',
      config: { question: 'Does {response} directly and sensibly answer {prompt}?', threshold: 0.7, model: '' },
    };
  }
  return { ...base, label: 'New block', inputs: [{ name: 'value' }], outputs: [{ name: 'result' }], code: "outputs['result'] = inputs['value']" };
}
function ensureNodeShape(node) {
  node.kind = ['python', 'llm', 'judge', 'agent2'].includes(node.kind) ? node.kind : 'python';
  node.config = node.config && typeof node.config === 'object' ? node.config : {};
  if (!Array.isArray(node.inputs)) node.inputs = [];
  if (!Array.isArray(node.outputs)) node.outputs = [];
  if (!Array.isArray(node.exits)) node.exits = [];
  if (typeof node.code !== 'string') node.code = '';
  if (node.kind === 'llm' || node.kind === 'agent2') {
    node.config.prompt_template = typeof node.config.prompt_template === 'string' ? node.config.prompt_template : '{prompt}';
    node.config.model = typeof node.config.model === 'string' ? node.config.model : '';
    if (!node.outputs.some((port) => port.name === 'response')) node.outputs.unshift({ name: 'response' });
  } else if (node.kind === 'judge') {
    node.config.question = typeof node.config.question === 'string' ? node.config.question : 'Does {response} directly and sensibly answer {prompt}?';
    node.config.threshold = Number.isFinite(Number(node.config.threshold)) ? Number(node.config.threshold) : 0.7;
    node.config.model = typeof node.config.model === 'string' ? node.config.model : '';
    ['prompt', 'response'].forEach((name) => { if (!node.inputs.some((port) => port.name === name)) node.inputs.push({ name }); });
    ['verdict', 'probability'].forEach((name) => { if (!node.outputs.some((port) => port.name === name)) node.outputs.push({ name }); });
  } else {
    node.config = {};
  }
  return node;
}
function mergeTemplateInputs(node, template, baseNames = []) {
  const names = [...new Set([...baseNames, ...Array.from(String(template || '').matchAll(TEMPLATE_RE), (match) => match[1])])];
  const existing = new Set(node.inputs.map((port) => port.name));
  names.forEach((name) => { if (!existing.has(name)) node.inputs.push({ name }); });
}
function showKindFields(kind) {
  $('#field-python').hidden = kind !== 'python';
  $('#field-llm').hidden = kind !== 'llm' && kind !== 'agent2';
  $('#agent-note').hidden = kind !== 'agent2';
  $('#model-override').hidden = kind === 'agent2';
  $('#field-judge').hidden = kind !== 'judge';
  $('#node-help').textContent = BLOCK_HELP[kind] || '';
}

async function editPythonInKoreCode(event) {
  event.preventDefault();
  const node = currentNode();
  if (!node || node.kind !== 'python') return;

  const link = event.currentTarget;
  const controller = new AbortController();
  const timeout = window.setTimeout(() => controller.abort(), 6_000);
  link.setAttribute('aria-disabled', 'true');
  const originalLabel = link.textContent;
  link.textContent = 'Opening KoreCode…';
  try {
    const payload = await request('/api/korecode/python-temp', {
      method: 'POST',
      body: JSON.stringify({
        content: $('#node-code').value,
        node_label: $('#node-label').value.trim() || node.label,
        input_names: node.inputs.map((port) => port.name),
        input_values: resolveInputs(node),
      }),
      signal: controller.signal,
    });
    const path = String(payload.path || '').trim();
    const koreCodeUrl = String(payload.korecode_url || '').replace(/\/+$/, '');
    if (!path || !koreCodeUrl) throw new Error('KoreCode did not return an editor location.');

    const destination = `${koreCodeUrl}?${new URLSearchParams({ path }).toString()}`;
    window.location.assign(destination);
  } catch (error) {
    const message = error.name === 'AbortError'
      ? 'KoreCode did not respond within six seconds.'
      : error.message;
    setStatus(`Could not open KoreCode: ${message}`, 'error');
  } finally {
    window.clearTimeout(timeout);
    link.removeAttribute('aria-disabled');
    link.textContent = originalLabel;
  }
}
function portPosition(node, portName, output) {
  const ports = output ? node.outputs : node.inputs;
  const index = ports.findIndex((port) => port.name === portName);
  const exitIndex = portName !== TRIGGER_PORT && isTriggerPort(portName) ? (node.exits || []).indexOf(portName.slice(TRIGGER_PORT.length)) : -1;
  const y = portName === TRIGGER_PORT ? 52 : exitIndex >= 0 ? 74 + exitIndex * EXIT_ROW : 79 + (node.exits?.length || 0) * EXIT_ROW + Math.max(index, 0) * 20;
  return { x: node.position.x + (output ? 220 : 0), y: node.position.y + y };
}

async function request(path, options = {}) {
  const response = await fetch(path, { headers: { 'Content-Type': 'application/json' }, ...options });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.detail || `Request failed (${response.status})`);
  return data;
}

const LOCK_SHUT = svgIconMask('lock-svgrepo-com', { size: 13 });
const LOCK_OPEN = svgIconMask('unlock-svgrepo-com', { size: 13 });
const isProtected = () => state.network?.protected === true;

// Protected networks stay runnable but refuse every edit and deletion.
function applyProtection() {
  updateTools();
  const localRun = Boolean(checking || state.running || state.activeNodeId);
  const busy = localRun || Boolean(state.liveNodeId);
  const on = isProtected() || busy;
  document.querySelectorAll('#node-form input, #node-form textarea, #node-form select, #node-form button, #add-node, #new-node-kind, #delete-node, #delete-network').forEach((el) => { el.disabled = on; });
  document.querySelectorAll('#run-network, #step-network, #play-selected, .kan-node-play, #new-network, #duplicate-network').forEach((el) => { el.disabled = busy; });
  $('#network-list').inert = localRun;
  document.querySelectorAll('#data-form [data-default]').forEach(el => { el.disabled = on; });
  document.querySelectorAll('#data-form textarea').forEach(el => { el.readOnly = busy; });
  document.querySelectorAll('#data-form [data-reset]').forEach(el => { el.disabled = busy; });
  nodeLayer.querySelectorAll('.kan-port').forEach((port) => { port.disabled = on; });
  document.querySelectorAll('.kan-lock').forEach((el) => { el.disabled = busy; });
  if (!localRun) $('#run-network').textContent = state.liveNodeId ? 'Running' : 'Run network';
  $('#network-title').readOnly = on;
  document.querySelectorAll('.kan-network-name').forEach((el) => { el.readOnly = on; });
  $('#protected-note').hidden = !isProtected();
  graphStage.classList.toggle('kan-protected', on);
}

async function toggleProtection(networkId) {
  if (networkId !== state.network?.id && !await loadNetwork(networkId)) return;
  state.network.protected = !isProtected();
  state.pendingOutput = null;
  await persist({ refreshList: true, force: true });
  render();
  setStatus(isProtected() ? 'Network protected: it can run but not be edited or deleted.' : 'Protection cleared.', 'ok');
}

async function loadList() {
  const { networks } = await request('/api/networks');
  state.networkList = networks;
  const list = $('#network-list');
  list.innerHTML = networks.map((network) => {
    const active = network.id === state.network?.id;
    const name = active ? `<input class="kan-network-name" aria-label="Network name" value="${escapeHtml(state.network.title)}">` : `<button type="button" class="kan-open">${escapeHtml(network.title)}</button>`;
    return `<div class="kan-network-item ${active ? 'active' : ''}" data-id="${escapeHtml(network.id)}">${name}<div class="kan-network-meta"><small>${network.node_count} blocks</small><button type="button" class="kan-lock ${network.protected ? 'on' : ''}" data-lock="${escapeHtml(network.id)}" aria-pressed="${network.protected ? 'true' : 'false'}" title="${network.protected ? 'Protected: click to allow editing' : 'Protect from edits and deletion'}">${network.protected ? LOCK_SHUT : LOCK_OPEN}</button></div></div>`;
  }).join('');
  list.querySelectorAll('[data-id]').forEach((item) => item.addEventListener('click', () => { if (item.dataset.id !== state.network?.id) loadNetwork(item.dataset.id); }));
  list.querySelectorAll('[data-lock]').forEach((button) => button.addEventListener('click', (event) => { event.stopPropagation(); toggleProtection(button.dataset.lock).catch((error) => setStatus(error.message, 'error')); }));
  applyProtection();
  list.querySelector('.kan-network-name')?.addEventListener('input', (event) => { state.network.title = event.target.value; $('#network-title').value = event.target.value; });
  list.querySelector('.kan-network-name')?.addEventListener('change', () => persist({ refreshList: true }));
  return networks;
}

let loadSequence = 0;
async function loadNetwork(networkId) {
  const sequence = ++loadSequence;
  await saveChain;
  const { network } = await request(`/api/networks/${encodeURIComponent(networkId)}`);
  if (sequence !== loadSequence || state.running || state.activeNodeId) return false;
  // Keep the old graph and its handlers together until the new view is ready.
  let saved = {}, progress = {}, loadError;
  try {
    [saved, progress] = await Promise.all(['state', 'progress'].map((part) =>
      request('/api/networks/' + encodeURIComponent(networkId) + '/' + part)));
  } catch (error) { loadError = error; }
  if (sequence !== loadSequence || state.running || state.activeNodeId) return false;
  network.nodes.forEach(ensureNodeShape);
  state.network        = network;
  try { localStorage.setItem('kan.lastNetwork', network.id); } catch { /* storage unavailable */ }
  state.selectedNodeId = null;
  state.pendingOutput  = null;
  state.run            = saved.run || null;
  state.liveNodeId     = null;
  resetStatus();
  state.edits          = saved.edits || {};
  if (loadError) setStatus(loadError.message, 'error');
  else if (progress.running) showProgress(progress);
  else showSavedStatus();
  $('#network-title').value = network.title;
  recentre({ revealContent: true });
  history.reset(network);
  saveError = null;
  if (!state.liveNodeId) liveEntries = [];
  $('#block-search').value = '';
  $('#checks').textContent = 'Choose Validate to check this network.';
  openView('data');
  await loadList();
  return sequence === loadSequence;
}

function render({ inspector = true } = {}) {
  const network = state.network;
  if (!network) return;
  // Keep the live drag elements intact during status updates. Drop renders the latest state.
  if (state.dragging?.network === network) return;
  network.nodes.forEach(ensureNodeShape);
  $('#network-title').value = network.title;
  $('#canvas-hint').hidden  = network.nodes.length > 0;
  nodeLayer.innerHTML = '';
  edgeLayer.innerHTML = '';
  network.nodes.forEach(renderNode);
  drawEdges();
  fitLayers();
  if (inspector) renderInspector();
  renderData();
  applyProtection();
}

// One DOM measuring pass per redraw; routing then works on plain numbers.
let layout = null;
function measureLayout() {
  const origin = nodeLayer.getBoundingClientRect();
  const result = { boxes: new Map(), dots: new Map() };
  nodeLayer.querySelectorAll('[data-node-id]').forEach((article) => {
    const id = article.dataset.nodeId, box = article.getBoundingClientRect();
    result.boxes.set(id, { id, left: (box.left - origin.left) / zoom, right: (box.right - origin.left) / zoom, top: (box.top - origin.top) / zoom, bottom: (box.bottom - origin.top) / zoom });
    article.querySelectorAll('.kan-port[data-port]').forEach((port) => {
      const dot = port.querySelector('.kan-port-dot').getBoundingClientRect();
      const side = port.classList.contains('kan-port--output') ? 'out' : 'in';
      result.dots.set(`${id}|${side}|${port.dataset.port}`, { x: (dot.left + dot.width / 2 - origin.left) / zoom, y: (dot.top + dot.height / 2 - origin.top) / zoom });
    });
  });
  return result;
}

function dotCenter(node, portName, output) {
  const cached = layout?.dots.get(`${node.id}|${output ? 'out' : 'in'}|${portName}`);
  if (cached) return cached;
  const article = nodeLayer.querySelector(`[data-node-id="${CSS.escape(node.id)}"]`);
  const port    = article?.querySelector(`.kan-port--${output ? 'output' : 'input'}[data-port="${CSS.escape(portName)}"] .kan-port-dot`);
  if (!port) return portPosition(node, portName, output);
  const origin = nodeLayer.getBoundingClientRect();
  const box    = port.getBoundingClientRect();
  return { x: (box.left + box.width / 2 - origin.left) / zoom, y: (box.top + box.height / 2 - origin.top) / zoom };
}

function nodeBox(node) {
  const cached = layout?.boxes.get(node.id);
  if (cached) return cached;
  const article = nodeLayer.querySelector(`[data-node-id="${CSS.escape(node.id)}"]`);
  if (!article) return { id: node.id, left: node.position.x, right: node.position.x + 220, top: node.position.y, bottom: node.position.y + nodeHeight(node) };
  const origin = nodeLayer.getBoundingClientRect();
  const box    = article.getBoundingClientRect();
  return { id: node.id, left: (box.left - origin.left) / zoom, right: (box.right - origin.left) / zoom, top: (box.top - origin.top) / zoom, bottom: (box.bottom - origin.top) / zoom };
}

const WIRE_MARGIN = 8;
const WIRE_STUB = 26;
const WIRE_MIN_STUB = 12;
const WIRE_PITCH = 20;
const WIRE_CROSS_COST = 120;
const WIRE_TRIGGER_CROSS_COST = 400;
const TRUNK_BREAK_COST = 40;
const WIRE_DEVIATION_COST = 0.004;
const WIRE_CORNER_COST = 150;

// Area between a route and the straight line joining its ends: routes hugging that line score lower.
function deviation(points, from, to) {
  const dx = to.x - from.x, dy = to.y - from.y, span = Math.hypot(dx, dy) || 1;
  const offLine = (p) => Math.abs((p.x - from.x) * dy - (p.y - from.y) * dx) / span;
  let area = 0;
  for (let i = 0; i < points.length - 1; i += 1) area += (Math.abs(points[i + 1].x - points[i].x) + Math.abs(points[i + 1].y - points[i].y)) * (offLine(points[i]) + offLine(points[i + 1])) / 2;
  return area;
}

function segmentHitsBox(a, b, box) {
  const m = WIRE_MARGIN;
  if (Math.abs(a.y - b.y) < 0.01) return a.y > box.top - m && a.y < box.bottom + m && Math.max(a.x, b.x) > box.left - m && Math.min(a.x, b.x) < box.right + m;
  return a.x > box.left - m && a.x < box.right + m && Math.max(a.y, b.y) > box.top - m && Math.min(a.y, b.y) < box.bottom + m;
}

function simplifyPoints(points) {
  const out = [];
  points.forEach((point) => {
    if (out.length && Math.abs(out.at(-1).x - point.x) < 0.01 && Math.abs(out.at(-1).y - point.y) < 0.01) return;
    out.push(point);
  });
  for (let i = out.length - 2; i > 0; i -= 1) {
    const p = out[i - 1], q = out[i], r = out[i + 1];
    if ((Math.abs(p.x - q.x) < 0.01 && Math.abs(q.x - r.x) < 0.01) || (Math.abs(p.y - q.y) < 0.01 && Math.abs(q.y - r.y) < 0.01)) out.splice(i, 1);
  }
  return out;
}

// Every lane sits on one global grid of WIRE_PITCH; different wires may never share a lane and should avoid the neighbouring one.
function laneConflict(a, b, wire, used) {
  const horizontal = Math.abs(a.y - b.y) < 0.01;
  const pos = horizontal ? a.y : a.x;
  const lo = horizontal ? Math.min(a.x, b.x) : Math.min(a.y, b.y), hi = horizontal ? Math.max(a.x, b.x) : Math.max(a.y, b.y);
  let cost = 0;
  used.forEach((run) => {
    if (run.horizontal !== horizontal) {
      const sameWire = run.kind === wire.kind && run.key === wire.key;
      if (!sameWire && run.pos > lo + 1 && run.pos < hi - 1 && pos > run.lo + 1 && pos < run.hi - 1) cost += wire.kind === 'data' && run.kind === 'trigger' ? WIRE_TRIGGER_CROSS_COST : WIRE_CROSS_COST;
      return;
    }
    const gap = Math.abs(run.pos - pos);
    // Sharing a lane with a sibling wire from the same output is rewarded, so branches merge into one line.
    if (gap < 0.01 && run.kind === wire.kind && run.key === wire.key) { cost -= 0.9 * Math.max(0, Math.min(hi, run.hi) - Math.max(lo, run.lo)); return; }
    if ( gap >= WIRE_PITCH * 1.5 || run.hi + WIRE_PITCH <= lo || run.lo - WIRE_PITCH >= hi || (run.kind === wire.kind && run.key === wire.key)) return;
    // A short overlap must be cheaper than a long one so refinement can move bends apart one lane at a time.
    const overlap = Math.min(hi, run.hi) - Math.max(lo, run.lo);
    if (gap >= WIRE_PITCH / 2) cost += 60;
    else cost += overlap > 0 ? 5000 + overlap : 600;
  });
  return cost;
}

// Circuit-board route: horizontal out of the dot, then the cheapest orthogonal path that stays clear of every block and of other lanes.

function routePoints(from, to, sourceId, targetId, boxes, wire, used) {
  const xsList = [], xtList = [], ysSet = new Set();
  const gridUp = (v) => Math.ceil(v / WIRE_PITCH) * WIRE_PITCH, gridDown = (v) => Math.floor(v / WIRE_PITCH) * WIRE_PITCH;
  for (let k = 0; k < 10; k += 1) { xsList.push(gridUp(from.x + WIRE_MIN_STUB) + k * WIRE_PITCH); xtList.push(gridDown(to.x - WIRE_MIN_STUB) - k * WIRE_PITCH); }
  // Wires from the same output share one exit lane so they leave as a single trunk.
  const trunk = wire.trunks.get(wire.key);
  if (trunk !== undefined && !xsList.includes(trunk)) xsList.unshift(trunk);
  const sorted = boxes.slice().sort((m, n) => m.top - n.top);
  // Only blocks near this wire's horizontal span offer channel rows, so distant blocks cannot change its route.
  const spanLo = Math.min(from.x, to.x) - WIRE_STUB - 10 * WIRE_PITCH, spanHi = Math.max(from.x, to.x) + WIRE_STUB + 10 * WIRE_PITCH;
  const near = sorted.filter((box) => box.right > spanLo && box.left < spanHi);
  near.forEach((box) => { ysSet.add(gridDown(box.top - 14)); ysSet.add(gridUp(box.bottom + 14)); });
  near.forEach((box, i) => { if (near[i + 1] && near[i + 1].top - box.bottom > 2 * WIRE_MARGIN + 6) ysSet.add(Math.round((box.bottom + near[i + 1].top) / 2 / WIRE_PITCH) * WIRE_PITCH); });
  for (let y = gridDown(Math.min(from.y, to.y)) - 2 * WIRE_PITCH; y <= Math.max(from.y, to.y) + 3 * WIRE_PITCH; y += WIRE_PITCH) ysSet.add(y);
  const ys = [...ysSet].filter((y) => y !== from.y && y !== to.y);
  const candidates = [];
  for (let x = gridUp(from.x + WIRE_MIN_STUB); x <= to.x - WIRE_MIN_STUB; x += WIRE_PITCH) candidates.push([from, { x, y: from.y }, { x, y: to.y }, to]);
  xsList.forEach((xs) => xtList.forEach((xt) => ys.forEach((y) => candidates.push([from, { x: xs, y: from.y }, { x: xs, y }, { x: xt, y }, { x: xt, y: to.y }, to]))));
  let best = null, bestCost = Infinity;
  candidates.forEach((raw) => {
    const points = simplifyPoints(raw);
    let cost = (points.length - 2) * WIRE_CORNER_COST;
    if (trunk !== undefined && points.length > 2 && Math.abs(points[1].x - trunk) > 0.01) cost += TRUNK_BREAK_COST;
    for (let i = 0; i < points.length - 1 && cost < bestCost; i += 1) {
      const a = points[i], b = points[i + 1];
      cost += Math.abs(b.x - a.x) + Math.abs(b.y - a.y);
      boxes.forEach((box) => {
        const own = (i === 0 && box.id === sourceId) || (i === points.length - 2 && box.id === targetId);
        if (!own && segmentHitsBox(a, b, box)) cost += 10000;
      });
      cost += laneConflict(a, b, wire, used);
    }
    cost += WIRE_DEVIATION_COST * deviation(points, from, to);
    if (cost < bestCost) { bestCost = cost; best = points; }
  });
  if (best.length > 2 && !wire.trunks.has(wire.key)) wire.trunks.set(wire.key, best[1].x);
  for (let i = 0; i < best.length - 1; i += 1) {
    const a = best[i], b = best[i + 1], horizontal = Math.abs(a.y - b.y) < 0.01;
    used.push({ horizontal, pos: horizontal ? a.y : a.x, lo: horizontal ? Math.min(a.x, b.x) : Math.min(a.y, b.y), hi: horizontal ? Math.max(a.x, b.x) : Math.max(a.y, b.y), kind: wire.kind, key: wire.key });
  }
  return best;
}

// Rounded corners, plus a small hop wherever a horizontal run crosses a vertical run of an unrelated wire.
function roundedPath(points, crossings = [], radius = 5, hop = 7) {
  let hopGaps = '';
  const trim = (from, to, amount) => {
    const length = Math.hypot(to.x - from.x, to.y - from.y) || 1;
    return { x: from.x + ((to.x - from.x) / length) * amount, y: from.y + ((to.y - from.y) / length) * amount };
  };
  const length = (a, b) => Math.hypot(b.x - a.x, b.y - a.y);
  let d = `M ${points[0].x} ${points[0].y}`;
  for (let i = 0; i < points.length - 1; i += 1) {
    const a = points[i], b = points[i + 1];
    const r0 = i > 0 ? Math.min(radius, length(a, b) / 2, length(points[i - 1], a) / 2) : 0;
    const r1 = i < points.length - 2 ? Math.min(radius, length(a, b) / 2, length(b, points[i + 2]) / 2) : 0;
    const start = r0 ? trim(a, b, r0) : a, end = r1 ? trim(b, a, r1) : b;
    if (i > 0) d += ` Q ${a.x} ${a.y} ${start.x} ${start.y}`;
    if (Math.abs(a.y - b.y) < 0.01) {
      const dir = Math.sign(b.x - a.x) || 1;
      const xs = crossings.filter((c) => c.y1 < a.y && c.y2 > a.y && (c.x - start.x) * dir > hop && (end.x - c.x) * dir > hop).map((c) => c.x).sort((m, n) => (m - n) * dir).filter((x, k, all) => k === 0 || Math.abs(x - all[k - 1]) > hop * 2);
      xs.forEach((x) => { hopGaps += ` M ${x} ${a.y - hop - 2.5} L ${x} ${a.y - hop + 2.5}`; d += ` L ${x - dir * hop} ${a.y} A ${hop} ${hop} 0 0 ${dir > 0 ? 1 : 0} ${x + dir * hop} ${a.y}`; });
    }
    d += ` L ${end.x} ${end.y}`;
  }
  return { d, gaps: hopGaps };
}

function verticalRuns(points, key) {
  const runs = [];
  for (let i = 0; i < points.length - 1; i += 1) {
    const a = points[i], b = points[i + 1];
    if (Math.abs(a.x - b.x) < 0.01 && Math.abs(a.y - b.y) > 0.01) runs.push({ key, x: a.x, y1: Math.min(a.y, b.y), y2: Math.max(a.y, b.y) });
  }
  return runs;
}

function chevronPath(points) {
  let d = '';
  for (let i = 0; i < points.length - 1; i += 1) {
    const a = points[i], b = points[i + 1], length = Math.hypot(b.x - a.x, b.y - a.y);
    if (length < 4) continue;
    const ux = (b.x - a.x) / length, uy = (b.y - a.y) / length, nx = -uy, ny = ux;
    for (let at = 6; at <= length - 3; at += 9) {
      const cx = a.x + ux * at, cy = a.y + uy * at;
      d += `M ${cx - ux * 2.5 + nx * 2.5} ${cy - uy * 2.5 + ny * 2.5} L ${cx + ux * 2} ${cy + uy * 2} L ${cx - ux * 2.5 - nx * 2.5} ${cy - uy * 2.5 - ny * 2.5} `;
    }
  }
  return d;
}

// 32 muted tones of similar brightness; stepping by 11 keeps consecutive picks far apart in hue.
const WIRE_PALETTE = Array.from({ length: 32 }, (_, i) => `hsl(${(((i * 11) % 32) * 11.25 + 5).toFixed(1)}, 38%, 62%)`);

const colourMemory = new Map();

const drawnWires = [];
function drawEdges() {
  drawnWires.length = 0;
  layout = measureLayout();
  try { drawWires(); } finally { layout = null; }
}

function drawWires() {
  const wires = [];
  const boxes = state.network.nodes.map(nodeBox);
  (state.network.triggers || []).forEach((trigger) => {
    const source = state.network.nodes.find((node) => node.id === trigger.source_node);
    const target = state.network.nodes.find((node) => node.id === trigger.target_node);
    if (!source || !target) return;
    const port = exitPort(trigger.name);
    const key = `${source.id}|${port}`;
    const spec = { from: dotCenter(source, port, true), to: dotCenter(target, TRIGGER_PORT, false), sourceId: source.id, targetId: target.id, wire: { kind: 'trigger', key, id: `${key}>${trigger.target_node}.${trigger.name}` } };
    wires.push({ key, points: null, spec, trigger, title: `${trigger.name === NEXT_EXIT ? 'Next' : `Exit ${trigger.name}`}: ${source.label} → ${target.label}` });
  });
  state.network.edges.forEach((edge) => {
    const fromNode = state.network.nodes.find((node) => node.id === edge.source_node);
    const toNode   = state.network.nodes.find((node) => node.id === edge.target_node);
    if (!fromNode || !toNode) return;
    const key = `${fromNode.id}|${edge.source_port}`;
    const spec = { from: dotCenter(fromNode, edge.source_port, true), to: dotCenter(toNode, edge.target_port, false), sourceId: fromNode.id, targetId: toNode.id, wire: { kind: 'data', key, id: `${key}>${edge.target_node}.${edge.target_port}` } };
    wires.push({ key, points: null, spec, edge, title: `${fromNode.label}.${edge.source_port} → ${toNode.label}.${edge.target_port}` });
  });
  // Greedy routing depends on order, so route forwards and backwards, keep the layout with fewer lane clashes, then re-route each wire once against all the others.
  const laneRuns = (points, wire) => points.slice(1).map((b, i) => {
    const a = points[i], horizontal = Math.abs(a.y - b.y) < 0.01;
    return { horizontal, pos: horizontal ? a.y : a.x, lo: horizontal ? Math.min(a.x, b.x) : Math.min(a.y, b.y), hi: horizontal ? Math.max(a.x, b.x) : Math.max(a.y, b.y), kind: wire.kind, key: wire.key };
  });
  const routeAll = (order) => {
    const attemptUsed = [], attemptTrunks = new Map(), result = new Map();
    order.forEach((wire) => {
      const { from, to, sourceId, targetId } = wire.spec;
      result.set(wire, routePoints(from, to, sourceId, targetId, boxes, { ...wire.spec.wire, trunks: attemptTrunks }, attemptUsed));
    });
    return result;
  };
  // Per-wire penalty of a layout: lane clashes plus any block it runs through.
  const wireScores = (result) => {
    const seen = [], scores = new Map();
    result.forEach((points, wire) => {
      let score = 0;
      const { sourceId, targetId } = wire.spec;
      for (let i = 0; i < points.length - 1; i += 1) {
        score += laneConflict(points[i], points[i + 1], wire.spec.wire, seen);
        boxes.forEach((box) => {
          const own = (i === 0 && box.id === sourceId) || (i === points.length - 2 && box.id === targetId);
          if (!own && segmentHitsBox(points[i], points[i + 1], box)) score += 10000;
        });
      }
      scores.set(wire, score);
      seen.push(...laneRuns(points, wire.spec.wire));
    });
    return scores;
  };
  const clashScore = (result) => [...wireScores(result).values()].reduce((sum, v) => sum + Math.max(0, v), 0);
  const refine = (initial) => {
    const current = new Map(initial);
    if (wires.length < 2) return current;
    const secondTrunks = new Map();
    wires.forEach((wire) => {
      const others = wires.filter((w) => w !== wire).flatMap((w) => laneRuns(current.get(w), w.spec.wire));
      const { from, to, sourceId, targetId } = wire.spec;
      current.set(wire, routePoints(from, to, sourceId, targetId, boxes, { ...wire.spec.wire, trunks: secondTrunks }, others));
    });
    return current;
  };
  if (wires.length) {
    let best = refine(routeAll(wires)), bestScore = clashScore(best);
    const attempt = (order) => {
      const layoutTry = refine(routeAll(order)), score = clashScore(layoutTry);
      if (score < bestScore) { best = layoutTry; bestScore = score; }
    };
    if (wires.length > 1) attempt(wires.slice().reverse());
    // Wires still clashing are routed first, so they claim their lanes before the others settle.
    for (let round = 0; round < 3 && bestScore >= 150; round += 1) {
      const scores = wireScores(best);
      const troubled = wires.filter((wire) => scores.get(wire) >= 150), rest = wires.filter((wire) => !(scores.get(wire) >= 150));
      attempt([...troubled, ...rest]);
    }
    wires.forEach((wire) => { wire.points = best.get(wire); });
  }
  const hopWires = [];
  const wireColors = new Map();
  // A source keeps its colour while it has connections; a new source takes the lowest unused tone.
  const liveKeys = [...new Set(wires.filter((wire) => !wire.trigger).map((wire) => wire.key))];
  const remembered = colourMemory.get(state.network.id) || new Map();
  colourMemory.set(state.network.id, remembered);
  [...remembered.keys()].forEach((key) => { if (!liveKeys.includes(key)) remembered.delete(key); });
  liveKeys.forEach((key) => {
    if (remembered.has(key)) return;
    const taken = new Set(remembered.values());
    let index = 0;
    while (taken.has(index) && index < WIRE_PALETTE.length) index += 1;
    remembered.set(key, index % WIRE_PALETTE.length);
  });
  liveKeys.forEach((key) => wireColors.set(key, WIRE_PALETTE[remembered.get(key)]));
  const colorFor = (key) => wireColors.get(key);
  const runs = wires.filter((wire) => !wire.trigger).flatMap((wire) => verticalRuns(wire.points, wire.key));
  wires.forEach((wire) => {
    const path = document.createElementNS('http://www.w3.org/2000/svg', 'path');
    const tip = document.createElementNS('http://www.w3.org/2000/svg', 'title');
    tip.textContent = wire.title;
    path.append(tip);
    if (wire.trigger) {
      path.setAttribute('d', chevronPath(wire.points));
      path.classList.add('kan-edge-trigger');
      if (wire.trigger.name !== NEXT_EXIT) path.classList.add('kan-edge-exit');
    } else {
      const { d, gaps } = roundedPath(wire.points, runs.filter((run) => run.key !== wire.key));
      path.setAttribute('d', d);
      path.style.stroke = colorFor(wire.key);
      if (gaps) hopWires.push({ path, gaps });
      if (state.run?.nodes?.[wire.edge.source_node]?.status === 'completed') path.classList.add('kan-edge-live');
    }
    drawnWires.push({ path, ...wire.spec });
    edgeLayer.append(path);
  });
  // Break the crossed wire under each hop so the hopping wire visibly passes over it.
  hopWires.forEach(({ path, gaps }) => {
    const gap = document.createElementNS('http://www.w3.org/2000/svg', 'path');
    gap.setAttribute('d', gaps);
    gap.classList.add('kan-edge-gap');
    edgeLayer.append(gap, path);
  });
}

function preview(value) {
  const text = value === undefined ? '—' : typeof value === 'string' ? value : JSON.stringify(value);
  const flat = String(text).replace(/\s+/g, ' ');
  return flat.length > 40 ? `${flat.slice(0, 40)}…` : flat;
}

function ioPreview(node, result) {
  if (!result) return '';
  const inputs = resolveInputs(node);
  const outputs = outputValues(node.id);
  const row = (dir, port, value) => `<div class="kan-io-row kan-io-row--${dir}" title="${escapeHtml(pretty(value))}"><b>${dir === 'in' ? '&rarr;' : '&larr;'} ${escapeHtml(port.name)}</b><span>${escapeHtml(preview(value))}</span></div>`;
  const error = result.error ? `<div class="kan-io-error">${escapeHtml(preview(result.error))}</div>` : '';
  return `<div class="kan-io">${node.inputs.map((port) => row('in', port, inputs[port.name])).join('')}${node.outputs.map((port) => row('out', port, outputs[port.name])).join('')}${error}</div>`;
}

function portValue(value, result) {
  if (!result) return '';
  const text = preview(value);
  return `<em class="${text.length > 6 ? 'long' : ''}" title="${escapeHtml(pretty(value))}">${escapeHtml(text)}</em>`;
}

const TRIGGER_PORT = '⚡';
const NEXT_EXIT = 'next';
const isTriggerPort = (name) => typeof name === 'string' && name.startsWith(TRIGGER_PORT);
const exitPort = (name) => name === NEXT_EXIT ? TRIGGER_PORT : TRIGGER_PORT + name;
function exitButton(node, name) {
  const port = exitPort(name);
  const pending = state.pendingOutput?.nodeId === node.id && state.pendingOutput?.portName === port;
  return `<button type="button" class="kan-port kan-port--trigger kan-port--exit kan-port--output ${pending ? 'pending' : ''}" data-port="${escapeHtml(port)}" title="Exit: click, then click a block\u2019s left trigger dot. Fired by trigger('${escapeHtml(name)}')"><span class="kan-port-text">${escapeHtml(name)}</span><i class="kan-port-dot"></i></button>`;
}
function triggerPort(node, output) {
  const pending = output && state.pendingOutput?.nodeId === node.id && state.pendingOutput?.portName === TRIGGER_PORT;
  const title = output ? 'Next: click, then click another block\u2019s left trigger dot. It runs when this block finishes' : 'Runs when the block linked here finishes, or fires one of its exits';
  return `<button type="button" class="kan-port kan-port--trigger kan-port--${output ? 'output' : 'input'} ${pending ? 'pending' : ''}" data-port="${TRIGGER_PORT}" title="${title}"><i class="kan-port-dot"></i></button>`;
}
function triggerRow(node) { return `<div class="kan-trigger-block"><div class="kan-trigger-bar">${triggerPort(node, false)}<span class="kan-trigger-label">NEXT</span>${triggerPort(node, true)}</div>${(node.exits || []).map((name) => `<div class="kan-exit-row">${exitButton(node, name)}</div>`).join('')}</div>`; }
function renderNode(node) {
  const result = state.run?.nodes?.[node.id];
  const element = document.createElement('article');
  element.className = `kan-node ${node.id === state.selectedNodeId ? 'selected' : ''} ${result?.status || ''} ${node.id === (state.liveNodeId || state.activeNodeId) ? 'active' : ''} kan-node--${node.kind || 'python'}`;
  const seq = triggeredBlocks().has(node.id)
    ? svgIconMask('bolt-svgrepo-com', { size: 13 })
    : escapeHtml(node.order ?? executionOrder().indexOf(node.id) + 1);
  const inValues = result ? resolveInputs(node) : {};
  const outValues = result ? outputValues(node.id) : {};
  element.dataset.nodeId = node.id;
  element.style.left = `${node.position.x}px`;
  element.style.top  = `${node.position.y}px`;
  element.style.minHeight = `${nodeHeight(node)}px`;
  element.innerHTML = `<div class="kan-node-head"><button type="button" class="kcui-icon-button kan-node-play" title="Run this block with its current inputs">${svgIconMask('play-svgrepo-com', { size: 13 })}</button><span class="kan-node-seq" title="Execution order">${seq || '-'}</span><span>${escapeHtml(node.label)}</span></div>${triggerRow(node)}<div class="kan-port-lines"><div class="kan-port-column">${node.inputs.map((port) => `<button type="button" class="kan-port kan-port--input" data-port="${escapeHtml(port.name)}"><i class="kan-port-dot"></i><span class="kan-port-text">${escapeHtml(port.name)}${portValue(inValues[port.name], result)}</span></button>`).join('')}</div><div class="kan-port-column">${node.outputs.map((port) => `<button type="button" class="kan-port kan-port--output ${state.pendingOutput?.nodeId === node.id && state.pendingOutput?.portName === port.name ? 'pending' : ''}" data-port="${escapeHtml(port.name)}"><span class="kan-port-text">${escapeHtml(port.name)}${portValue(outValues[port.name], result)}</span><i class="kan-port-dot"></i></button>`).join('')}</div></div>${result?.error ? `<div class="kan-io-error">${escapeHtml(preview(result.error))}</div>` : ''}`;
  const label = element.querySelector('.kan-node-head > span:last-child');
  label.tabIndex = 0;
  label.setAttribute('role', 'button');
  label.addEventListener('keydown', (event) => {
    if (event.key !== 'Enter' && event.key !== ' ') return;
    event.preventDefault();
    selectNode(node.id);
    nodeLayer.querySelector('.selected .kan-node-head > span:last-child')?.focus();
  });
  const play = element.querySelector('.kan-node-play');
  play.setAttribute('aria-label', 'Run block ' + node.label);
  play.addEventListener('pointerdown', (event) => event.stopPropagation());
  play.addEventListener('click', (event) => { event.stopPropagation(); state.selectedNodeId = node.id; playNode(node.id); });
  element.querySelector('.kan-node-head').addEventListener('pointerdown', (event) => { if (!event.target.closest('.kan-node-play')) beginDrag(event, node); });
  element.addEventListener('pointerdown', (event) => { if (event.button === 0 && !event.target.closest('.kan-port, .kan-node-play') && state.selectedNodeId !== node.id) selectNode(node.id); });
  element.addEventListener('click', (event) => { if (!event.target.closest('.kan-port')) selectNode(node.id); });
  element.querySelectorAll('.kan-port--output').forEach((port) => port.addEventListener('click', (event) => {
    event.stopPropagation();
    state.pendingOutput = { nodeId: node.id, portName: port.dataset.port };
    nodeLayer.querySelector('.kan-port.pending')?.classList.remove('pending');
    port.classList.add('pending');
  }));
  element.querySelectorAll('.kan-port--input').forEach((port) => port.addEventListener('click', (event) => { event.stopPropagation(); connectInput(node.id, port.dataset.port); }));
  nodeLayer.append(element);
}

function showTab(name) {
  document.querySelectorAll('.kan-tab').forEach((tab) => {
    const active = tab.dataset.tab === name;
    tab.classList.toggle('active', active);
    tab.setAttribute('aria-selected', String(active));
    tab.tabIndex = active ? 0 : -1;
  });
  $('#tab-networks').hidden = name !== 'networks';
  $('#tab-nodes').hidden = name !== 'nodes';
  $('#tab-templates').hidden = name !== 'templates';
  if (name === 'templates') loadTemplates();
}
const tabs = [...document.querySelectorAll('.kan-tab')];
tabs.forEach((tab, index) => {
  tab.setAttribute('aria-controls', 'tab-' + tab.dataset.tab);
  tab.addEventListener('click', () => showTab(tab.dataset.tab));
  tab.addEventListener('keydown', (event) => {
    const step = { ArrowRight: 1, ArrowLeft: -1, Home: -index, End: tabs.length - index - 1 }[event.key];
    if (step === undefined) return;
    event.preventDefault();
    const next = tabs[(index + step + tabs.length) % tabs.length];
    next.focus();
    showTab(next.dataset.tab);
  });
});
showTab('networks');
let templates = [];
async function loadTemplates() {
  try { templates = (await request('/api/templates')).templates; } catch (error) { setStatus(error.message, 'error'); return; }
  $('#template-list').innerHTML = templates.map((item) => `<div class="kan-template-item" data-id="${escapeHtml(item.id)}"><div class="kan-template-text"><strong>${escapeHtml(item.name)}</strong><small>${escapeHtml(item.description || '')}</small></div><button type="button" class="btn btn-secondary" data-add title="Add a copy to the current network">Add</button><button type="button" class="kcui-icon-button" data-del title="Remove this template">${svgIconMask('xmark-svgrepo-com', { size: 13 })}</button></div>`).join('') || '<div class="kan-empty-inspector">No templates yet. Select a block and use “Add To Templates”.</div>';
}
function addFromTemplate(item) {
  if (!state.network || isProtected() || checking || state.running || state.activeNodeId || state.liveNodeId) return;
  const node = ensureNodeShape({ ...structuredClone(item.node), id: id() });
  placeInView(node);
  state.network.nodes.push(node);
  recentre();
  persist();
  selectNode(node.id);
  setStatus(`Added ${node.label} from templates.`, 'ok');
}
$('#template-list').addEventListener('click', async (event) => {
  const row  = event.target.closest('.kan-template-item');
  const item = templates.find((t) => t.id === row?.dataset.id);
  if (!item) return;
  if (event.target.closest('[data-add]')) addFromTemplate(item);
  else if (event.target.closest('[data-del]')) {
    if (!await kcuiConfirm('Delete template', `Delete template “${item.name}”?`, { confirmLabel: 'Delete' })) return;
    try { await request(`/api/templates/${encodeURIComponent(item.id)}`, { method: 'DELETE' }); await loadTemplates(); } catch (error) { setStatus(error.message, 'error'); }
  }
});
$('#add-template').addEventListener('click', async () => {
  const node = currentNode();
  if (!node) return;
  try { await request('/api/templates', { method: 'POST', body: JSON.stringify({ node, name: node.label }) }); setStatus(`Saved “${node.label}” to Templates.`, 'ok'); await loadTemplates(); } catch (error) { setStatus(error.message, 'error'); }
});
function selectNode(nodeId) { state.selectedNodeId = nodeId; openView('data'); render(); showTab('nodes'); }
// Drop edges whose ports no longer exist, and keep a single connection per input
function pruneEdges() {
  const network = state.network;
  const seen = new Set();
  const before = network.edges.length;
  network.edges = network.edges.filter((edge) => {
    const from = network.nodes.find((node) => node.id === edge.source_node);
    const to   = network.nodes.find((node) => node.id === edge.target_node);
    if (!from?.outputs.some((port) => port.name === edge.source_port) || !to?.inputs.some((port) => port.name === edge.target_port)) return false;
    const key = `${edge.target_node}\u0000${edge.target_port}`;
    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  });
  if (network.edges.length !== before) render({ inspector: false });
}

function connectTrigger(sourceId, targetId, name = NEXT_EXIT) {
  const triggers = (state.network.triggers ||= []);
  const existing = triggers.find((item) => item.source_node === sourceId && item.name === name);
  state.pendingOutput = null;
  if (existing && existing.target_node === targetId) {
    state.network.triggers = triggers.filter((item) => item !== existing);
    setStatus('Link cleared.', 'ok');
  } else if (name === NEXT_EXIT && triggers.some((item) => item.name === NEXT_EXIT && item.target_node === targetId)) {
    setStatus('That block already follows another block. A block can follow only one.', 'error');
    render();
    return;
  } else {
    state.network.triggers = triggers.filter((item) => item !== existing);
    state.network.triggers.push({ name, source_node: sourceId, target_node: targetId });
    setStatus(name === NEXT_EXIT ? 'Next linked. It runs when this block finishes.' : `Exit linked. Call trigger('${name}') from the block code.`, 'ok');
  }
  render();
  persist();
}

function connectInput(targetNode, targetPort) {
  if (isProtected()) { setStatus('This network is protected. Clear the padlock to edit it.', 'error'); return; }
  if (!state.pendingOutput) { setStatus('Choose an output first.', 'error'); return; }
  const source = state.pendingOutput;
  if (source.nodeId === targetNode) { setStatus('A block cannot feed itself.', 'error'); return; }
  if (isTriggerPort(source.portName) !== (targetPort === TRIGGER_PORT)) { setStatus('Link trigger dots to trigger dots, and data ports to data ports.', 'error'); return; }
  if (targetPort === TRIGGER_PORT) { connectTrigger(source.nodeId, targetNode, source.portName === TRIGGER_PORT ? NEXT_EXIT : source.portName.slice(TRIGGER_PORT.length)); return; }
  const existing = state.network.edges.find((edge) => edge.target_node === targetNode && edge.target_port === targetPort);
  const same     = existing && existing.source_node === source.nodeId && existing.source_port === source.portName;
  state.network.edges = state.network.edges.filter((edge) => edge !== existing);
  if (same) {
    state.pendingOutput = null;
    render();
    persist();
    setStatus('Connection cleared.', 'ok');
    return;
  }
  state.network.edges.push({ id: `edge_${crypto.randomUUID().replaceAll('-', '').slice(0, 10)}`, source_node: source.nodeId, source_port: source.portName, target_node: targetNode, target_port: targetPort });
  state.pendingOutput = null;
  render();
  persist();
  setStatus('Ports connected.', 'ok');
}

let zoom = 1;
const zoomLabel = $('#zoom-reset');
// Size the layers to cover every node (plus a margin) so scrolling always reaches them at any zoom.
const CANVAS_MARGIN = 1000;
function fitLayers() {
  let right = 0, bottom = 0;
  nodeLayer.querySelectorAll('[data-node-id]').forEach((el) => {
    right  = Math.max(right, el.offsetLeft + el.offsetWidth);
    bottom = Math.max(bottom, el.offsetTop + el.offsetHeight);
  });
  const width  = Math.max(graphStage.clientWidth / zoom, right + CANVAS_MARGIN);
  const height = Math.max(graphStage.clientHeight / zoom, bottom + CANVAS_MARGIN);
  for (const layer of [nodeLayer, edgeLayer]) {
    layer.style.minWidth = layer.style.width = `${width}px`;
    layer.style.minHeight = layer.style.height = `${height}px`;
  }
  // The browser does not reliably refresh scroll extents after a transform-only change, so a layout-positioned sizer defines the scrollable area.
  if (!fitLayers.sizer) {
    fitLayers.sizer = document.createElement('div');
    fitLayers.sizer.style.cssText = 'position:absolute;width:1px;height:1px;visibility:hidden;pointer-events:none';
    graphStage.append(fitLayers.sizer);
  }
  fitLayers.sizer.style.left = `${Math.round(width * zoom) - 1}px`;
  fitLayers.sizer.style.top  = `${Math.round(height * zoom) - 1}px`;
}
// Keep a CANVAS_MARGIN border on every side of the blocks' bounding box by shifting all blocks, and the scroll with them so nothing moves on screen.
function recentre({ revealContent = false } = {}) {
  const nodes = state.network?.nodes || [];
  if (!nodes.length) { render(); return; }
  const dx = CANVAS_MARGIN - Math.min(...nodes.map((n) => n.position.x));
  const dy = CANVAS_MARGIN - Math.min(...nodes.map((n) => n.position.y));
  if (dx) nodes.forEach((n) => { n.position.x += dx; });
  if (dy) nodes.forEach((n) => { n.position.y += dy; });
  render();
  if (revealContent) {
    graphStage.scrollLeft = (CANVAS_MARGIN - 40) * zoom;
    graphStage.scrollTop  = (CANVAS_MARGIN - 40) * zoom;
  } else {
    graphStage.scrollLeft += dx * zoom;
    graphStage.scrollTop  += dy * zoom;
  }
}
function applyZoom() {
  nodeLayer.style.transform = edgeLayer.style.transform = `scale(${zoom})`;
  graphStage.style.backgroundSize = `${20 * zoom}px ${20 * zoom}px`;
  zoomLabel.textContent = `${Math.round(zoom * 100)}%`;
  fitLayers();
}
applyZoom();
graphStage.addEventListener('wheel', (event) => {
  if (!event.ctrlKey) return;
  event.preventDefault();
  const bounds = graphStage.getBoundingClientRect();
  zoomAt(zoom * (event.deltaY < 0 ? 1.1 : 1 / 1.1), event.clientX - bounds.left, event.clientY - bounds.top);
}, { passive: false });

function zoomAt(value, px = graphStage.clientWidth / 2, py = graphStage.clientHeight / 2) {
  const next = Math.min(2, Math.max(0.01, value));
  if (next === zoom) return;
  const wx = (px + graphStage.scrollLeft) / zoom, wy = (py + graphStage.scrollTop) / zoom;
  zoom = next;
  applyZoom();
  graphStage.scrollLeft = wx * zoom - px;
  graphStage.scrollTop  = wy * zoom - py;
}

$('#zoom-out').addEventListener('click', () => zoomAt(zoom / 1.2));
$('#zoom-in').addEventListener('click', () => zoomAt(zoom * 1.2));
zoomLabel.addEventListener('click', () => zoomAt(1));
$('#zoom-fit').addEventListener('click', () => {
  // Measure the rendered blocks so expanded ports count. Never move or save nodes.
  const blocks = [...nodeLayer.querySelectorAll('[data-node-id]')];
  if (!blocks.length) return zoomAt(1);
  const boxes = blocks.map(el => ({
    x: el.offsetLeft, y: el.offsetTop, width: el.offsetWidth, height: el.offsetHeight,
  }));
  // Return wires can extend beyond both outer blocks.
  if (edgeLayer.childElementCount) boxes.push(edgeLayer.getBBox());
  const left   = Math.min(...boxes.map(box => box.x));
  const top    = Math.min(...boxes.map(box => box.y));
  const width  = Math.max(...boxes.map(box => box.x + box.width)) - left;
  const height = Math.max(...boxes.map(box => box.y + box.height)) - top;
  const viewW  = graphStage.clientWidth;
  const viewH  = graphStage.clientHeight - 48;
  zoom = Math.min(1, Math.max(0.01, Math.min((viewW - 48) / width, (viewH - 48) / height)));
  applyZoom();
  graphStage.scrollLeft = (left + width / 2) * zoom - viewW / 2;
  graphStage.scrollTop  = (top + height / 2) * zoom - viewH / 2;
});

graphStage.addEventListener('pointerdown', (event) => {
  if (event.button !== 0 || event.target !== graphStage) return;
  event.preventDefault();
  const start = { x: event.clientX, y: event.clientY, left: graphStage.scrollLeft, top: graphStage.scrollTop };
  graphStage.classList.add('kan-panning');
  const move = (e) => {
    graphStage.scrollLeft = start.left - (e.clientX - start.x);
    graphStage.scrollTop  = start.top - (e.clientY - start.y);
  };
  const up = () => {
    graphStage.classList.remove('kan-panning');
    window.removeEventListener('pointermove', move);
  };
  window.addEventListener('pointermove', move);
  window.addEventListener('pointerup', up, { once: true });
});

function beginDrag(event, node) {
  if (event.button !== 0 || state.dragging) return;
  event.preventDefault();
  if (checking || isProtected() || state.running || state.activeNodeId || state.liveNodeId) return;
  const element = event.currentTarget.closest('.kan-node');
  if (state.selectedNodeId !== node.id) {
    openView('data');
    nodeLayer.querySelector('.kan-node.selected')?.classList.remove('selected');
    element.classList.add('selected');
    state.selectedNodeId = node.id;
    renderInspector();
    renderData();
    showTab('nodes');
  }
  const bounds = graphStage.getBoundingClientRect();
  state.dragging = {
    node, element, network: state.network, pointerId: event.pointerId,
    origin: { ...node.position }, boxes: measureLayout().boxes,
    wires: drawnWires.filter(w => w.sourceId === node.id || w.targetId === node.id),
    offsetX: (event.clientX - bounds.left + graphStage.scrollLeft) / zoom - node.position.x,
    offsetY: (event.clientY - bounds.top + graphStage.scrollTop) / zoom - node.position.y,
    frame: 0, pending: null,
  };
  // Crossing masks belong to the routed layout, not the drag preview.
  edgeLayer.querySelectorAll('.kan-edge-gap').forEach(gap => gap.style.display = 'none');
  window.addEventListener('pointermove', moveDrag);
  window.addEventListener('pointerup', endDrag);
  window.addEventListener('pointercancel', endDrag);
  window.addEventListener('blur', endDrag);
}
// PowerPoint-style snapping: pull a block into line with nearby block edges and with the ports it is wired to.
const SNAP_DISTANCE = 8;
function snapPosition(node, x, y) {
  const height = nodeHeight(node);
  const xs = [], ys = [];
  state.network.nodes.forEach((other) => {
    if (other.id === node.id) return;
    const ox = other.position.x, oy = other.position.y, oh = nodeHeight(other);
    xs.push([ox, x, other], [ox + 220, x, other], [ox, x + 220, other], [ox + 220, x + 220, other]);
    ys.push([oy, y, other], [oy + oh, y, other], [oy, y + height, other], [oy + oh, y + height, other]);
  });
  const ports = [];
  (state.network.edges || []).forEach((e) => {
    if (e.source_node === node.id) ports.push([e.target_node, e.target_port, false, e.source_port, true]);
    if (e.target_node === node.id) ports.push([e.source_node, e.source_port, true, e.target_port, false]);
  });
  (state.network.triggers || []).forEach((t) => {
    if (t.source_node === node.id) ports.push([t.target_node, TRIGGER_PORT, false, exitPort(t.name), true]);
    if (t.target_node === node.id) ports.push([t.source_node, TRIGGER_PORT, true, TRIGGER_PORT, false]);
  });
  ports.forEach(([otherId, otherPort, otherOut, ownPort, ownOut]) => {
    const other = state.network.nodes.find((n) => n.id === otherId);
    if (!other) return;
    ys.push([portPosition(other, otherPort, otherOut).y, y + portPosition(node, ownPort, ownOut).y - node.position.y, other]);
  });
  const pull = (pairs) => pairs.reduce((best, [target, current]) => {
    const delta = target - current;
    return Math.abs(delta) <= SNAP_DISTANCE / zoom && (best === null || Math.abs(delta) < Math.abs(best)) ? delta : best;
  }, null) ?? 0;
  const dx = pull(xs), dy = pull(ys);
  const snapped = { x: Math.max(10, x + dx), y: Math.max(10, y + dy), guides: [] };
  const ex = snapped.x - x, ey = snapped.y - y;
  const seen = new Set();
  xs.forEach(([target, current, other]) => {
    if (Math.abs(target - (current + ex)) > 0.5 || seen.has(`x${target}${other.id}`)) return;
    seen.add(`x${target}${other.id}`);
    const top = Math.min(other.position.y, snapped.y), bottom = Math.max(other.position.y + nodeHeight(other), snapped.y + height);
    snapped.guides.push({ x: target, y: top, w: 0, h: bottom - top });
  });
  ys.forEach(([target, current, other]) => {
    if (Math.abs(target - (current + ey)) > 0.5 || seen.has(`y${target}${other.id}`)) return;
    seen.add(`y${target}${other.id}`);
    const left = Math.min(other.position.x, snapped.x), right = Math.max(other.position.x + 220, snapped.x + 220);
    snapped.guides.push({ x: left, y: target, w: right - left, h: 0 });
  });
  return snapped;
}
function showGuides(guides) {
  nodeLayer.querySelectorAll('.kan-guide').forEach((el) => el.remove());
  guides.forEach((g) => {
    const el = document.createElement('div');
    el.className = 'kan-guide';
    el.style.cssText = `left:${g.x}px;top:${g.y}px;width:${g.w}px;height:${g.h}px`;
    nodeLayer.append(el);
  });
}
function moveDrag(event) {
  const drag = state.dragging;
  if (!drag || event.pointerId !== drag.pointerId) return;
  drag.pending = event;
  if (!drag.frame) drag.frame = requestAnimationFrame(paintDrag);
}
function paintDrag() {
  const drag = state.dragging;
  if (!drag || drag.network !== state.network) return;
  const { node, element, origin, pending: event } = drag;
  drag.frame   = 0;
  drag.pending = null;
  const bounds = graphStage.getBoundingClientRect();
  let x = Math.max(10, Math.round((event.clientX - bounds.left + graphStage.scrollLeft) / zoom - drag.offsetX));
  let y = Math.max(10, Math.round((event.clientY - bounds.top + graphStage.scrollTop) / zoom - drag.offsetY));
  let guides = [];
  if (!event.altKey) ({ x, y, guides } = snapPosition(node, x, y));
  x = keepWireGap(node, x, y, drag.boxes);
  showGuides(guides);
  node.position.x = x;
  node.position.y = y;
  const dx = x - origin.x, dy = y - origin.y;
  element.style.transform = `translate3d(${dx}px, ${dy}px, 0)`;
  // Only move the endpoints attached to this node. Full routing runs once on drop.
  for (const { path, from, to, sourceId, targetId } of drag.wires) {
    const start = sourceId === node.id ? { x: from.x + dx, y: from.y + dy } : from;
    const end   = targetId === node.id ? { x: to.x + dx, y: to.y + dy } : to;
    path.setAttribute('d', `M${start.x} ${start.y} L${end.x} ${end.y}`);
  }
}
// Blocks side by side keep a minimum gap so several wires always have clean lanes between them.
const MIN_BLOCK_GAP = 100;
function keepWireGap(node, x, y, boxes) {
  const own = boxes.get(node.id), width = own.right - own.left, height = own.bottom - own.top;
  let result = x;
  boxes.forEach((box) => {
    if (box.id === node.id) return;
    if (y >= box.bottom + WIRE_MARGIN || y + height <= box.top - WIRE_MARGIN) return;
    if (result + width + MIN_BLOCK_GAP <= box.left || result >= box.right + MIN_BLOCK_GAP) return;
    const left = box.left - MIN_BLOCK_GAP - width, right = box.right + MIN_BLOCK_GAP;
    result = Math.abs(result - left) <= Math.abs(result - right) && left >= 10 ? left : right;
  });
  return result;
}

function endDrag(event) {
  const drag = state.dragging;
  if (!drag || (event.type !== 'blur' && event.pointerId !== drag.pointerId)) return;
  window.removeEventListener('pointermove', moveDrag);
  window.removeEventListener('pointerup', endDrag);
  window.removeEventListener('pointercancel', endDrag);
  window.removeEventListener('blur', endDrag);
  cancelAnimationFrame(drag.frame);
  if (drag.pending) paintDrag();
  state.dragging = null;
  if (drag.network !== state.network) return;
  recentre();
  persist();
}

function renderInspector() {
  const node = currentNode();
  $('#empty-inspector').hidden = Boolean(node);
  $('#node-form').hidden       = !node;
  $('#node-actions').hidden    = !node;
  if (!node) {
    $('#input-ports').innerHTML = $('#output-ports').innerHTML = $('#exit-ports').innerHTML = '';
    $('#node-label').value = $('#node-code').value = '';
    return;
  }
  ensureNodeShape(node);
  $('#node-label').value = node.label;
  $('#node-order').value = node.order ?? executionOrder().indexOf(node.id) + 1;
  $('#node-kind').value = node.kind;
  $('#node-code').value  = node.code;
  $('#node-prompt-template').value = node.config.prompt_template || '';
  $('#node-llm-model').value = node.config.model || '';
  $('#node-question').value = node.config.question || '';
  $('#node-threshold').value = String(node.config.threshold ?? 0.7);
  $('#node-judge-model').value = node.config.model || '';
  showKindFields(node.kind);
  renderPorts($('#input-ports'), node.inputs, true);
  renderPorts($('#output-ports'), node.outputs, false);
  renderExits(node);
}
function renderExits(node) {
  const container = $('#exit-ports');
  container.innerHTML = node.exits.map((name, index) => `<div class="kan-port-row"><input data-index="${index}" value="${escapeHtml(name)}" aria-label="Exit name"><button type="button" class="kcui-icon-button kan-port-remove" data-remove="${index}" title="Remove exit">${svgIconMask('xmark-svgrepo-com', { size: 13 })}</button></div>`).join('');
  container.querySelectorAll('[data-remove]').forEach((button) => button.addEventListener('click', () => {
    const [name] = node.exits.splice(Number(button.dataset.remove), 1);
    state.network.triggers = (state.network.triggers || []).filter((item) => !(item.source_node === node.id && item.name === name));
    persist(); render();
  }));
}
function renderPorts(container, ports, isInput) {
  container.innerHTML = ports.map((port, index) => `<div class="kan-port-row"><input data-index="${index}" value="${escapeHtml(port.name)}" aria-label="${isInput ? 'Input' : 'Output'} port name"><button type="button" class="kcui-icon-button kan-port-remove" data-remove="${index}" title="Remove port">${svgIconMask('xmark-svgrepo-com', { size: 13 })}</button></div>`).join('');
  container.querySelectorAll('[data-remove]').forEach((button) => button.addEventListener('click', () => { ports.splice(Number(button.dataset.remove), 1); state.network.edges = state.network.edges.filter((edge) => isInput ? !(edge.target_node === currentNode().id && edge.target_port === button.parentElement.querySelector('input').value) : !(edge.source_node === currentNode().id && edge.source_port === button.parentElement.querySelector('input').value)); persist(); render(); }));
}

const pretty = (value) => value === undefined ? '' : JSON.stringify(value, null, 2);
const hasOwn = (object, key) => Object.prototype.hasOwnProperty.call(object || {}, key);
let stateChain = Promise.resolve();
function persistState() {
  if (!state.network) return stateChain;
  const id   = state.network.id;
  const body = JSON.stringify({ run: state.run, edits: state.edits });
  stateChain = stateChain.then(() => request(`/api/networks/${encodeURIComponent(id)}/state`, { method: 'PUT', body }).catch((error) => setStatus(`State save failed: ${error.message}`, 'error')));
  return stateChain;
}
function editsFor(nodeId) { return (state.edits[nodeId] ||= { inputs: {}, outputs: {} }); }
function outputValues(nodeId) { return { ...(state.run?.nodes?.[nodeId]?.outputs || {}), ...(state.edits[nodeId]?.outputs || {}) }; }

function resolveInputs(node) {
  const values = {};
  for (const port of node.inputs) {
    const edit = state.edits[node.id]?.inputs || {};
    const edge = state.network.edges.find((item) => item.target_node === node.id && item.target_port === port.name);
    const upstream = edge ? outputValues(edge.source_node) : {};
    if (hasOwn(edit, port.name)) values[port.name] = edit[port.name];
    else if (edge && hasOwn(upstream, edge.source_port)) values[port.name] = upstream[edge.source_port];
    else values[port.name] = 'default' in port ? port.default : null;
  }
  return values;
}

async function playNode(nodeId, progress = '') {
  const node = state.network?.nodes.find((item) => item.id === nodeId);
  if (!node) return false;
  if (!state.running && !await validateDraft(false, node)) return false;
  try {
    setStatus(`Running ${progress}${node.label}…`, 'running');
    state.activeNodeId = node.id;
    liveEntries = [{ node_id: node.id, status: 'running', started_ms: Date.now() }];
    render({ inspector: false });
    await saveChain;
    if (saveError) throw new Error(saveError);
    const { result } = await request('/api/run-node', { method: 'POST', body: JSON.stringify({ node, inputs: resolveInputs(node), network_id: state.network.id, outputs: Object.fromEntries(state.network.nodes.map((item) => [item.id, outputValues(item.id)])) }) });
    state.run ||= { nodes: {} };
    const { triggered, timeline, ...record } = result;
    liveEntries = [];
    (state.run.timeline ||= []).push(...(timeline || []));
    state.run.nodes[node.id] = record;
    Object.entries(triggered || {}).forEach(([id, item]) => { state.run.nodes[id] = item; });
    state.activeNodeId = state.liveNodeId = null;
    if (state.edits[node.id]) state.edits[node.id].outputs = {};
    persistState();
    render();
    setStatus(result.status === 'completed' ? `${node.label} completed in ${result.elapsed_seconds}s` : `${node.label} failed: ${result.error}`, result.status === 'completed' ? 'ok' : 'error');
    return result.status === 'completed';
  } catch (error) { liveEntries = []; state.activeNodeId = state.liveNodeId = null; render({ inspector: false }); setStatus(error.message, 'error'); return false; }
}

function triggeredBlocks() { return new Set((state.network.triggers || []).map((item) => item.target_node).filter(Boolean)); }
function executionOrder() {
  const links = [...state.network.edges, ...(state.network.triggers || [])]
    .filter((link) => link.target_node)
    .map((link) => [link.source_node, link.target_node]);
  const incoming = new Map(state.network.nodes.map((node) => [node.id, 0]));
  links.forEach(([, target]) => incoming.set(target, (incoming.get(target) || 0) + 1));
  const rank = new Map(state.network.nodes.map((node, index) => [node.id, [Number.isFinite(node.order) ? node.order : Infinity, index]]));
  const byRank = (a, b) => (rank.get(a)[0] - rank.get(b)[0]) || (rank.get(a)[1] - rank.get(b)[1]) || 0;
  const ready = state.network.nodes.filter((node) => !incoming.get(node.id)).map((node) => node.id);
  const order = [];
  while (ready.length) {
    ready.sort(byRank);
    const nodeId = ready.shift();
    order.push(nodeId);
    links.filter(([source]) => source === nodeId).forEach(([, target]) => { incoming.set(target, incoming.get(target) - 1); if (!incoming.get(target)) ready.push(target); });
  }
  return order;
}

async function stepNetwork() {
  if (!state.network) return;
  const order = executionOrder();
  if (order.length < state.network.nodes.length) { setStatus('This network contains a connection loop; remove it before running.', 'error'); return; }
  const next = order.find((nodeId) => state.run?.nodes?.[nodeId]?.status !== 'completed');
  if (!next) { setStatus('All blocks have run. Use a block’s play button to re-run it.', 'ok'); return; }
  state.selectedNodeId = next;
  await playNode(next, `${order.indexOf(next) + 1}/${order.length}: `);
}

function dataCard(kind, port, value, note, edited) {
  const name = escapeHtml(port.name);
  const buttons = (kind === 'inputs' ? `<button type="button" data-default="${name}">Use as default</button>` : '') + (edited ? `<button type="button" data-reset="${kind}:${name}">Reset</button>` : '');
  return `<div class="kan-data-item"><div class="kan-data-name">${name}<small>${escapeHtml(note)}${edited ? ' · edited' : ''}</small></div>`
    + `<textarea data-kind="${kind}" data-name="${name}" rows="${Math.min(10, Math.max(2, pretty(value).split('\n').length))}" spellcheck="false" placeholder="—">${escapeHtml(pretty(value))}</textarea>`
    + (buttons ? `<div class="kan-data-actions">${buttons}</div>` : '') + '</div>';
}

function renderData() {
  refreshView();
  const node = currentNode();
  $('#empty-data').hidden = Boolean(node);
  $('#data-form').hidden  = !node;
  if (!node) {
    $('#data-inputs').innerHTML = $('#data-outputs').innerHTML = '';
    $('#node-result').textContent = '';
    $('#data-status').textContent = '';
    $('#result-panel').hidden = true;
    return;
  }
  const result = state.run?.nodes?.[node.id];
  const edits  = state.edits[node.id] || { inputs: {}, outputs: {} };
  $('#result-panel').hidden = !result;
  if (result) $('#node-result').textContent = JSON.stringify(result, null, 2);
  const status = $('#data-status');
  status.className   = `kan-data-status ${result?.status || ''}`;
  status.textContent = result
    ? `Last run: ${result.status}${result.elapsed_seconds !== undefined ? ` in ${result.elapsed_seconds}s` : ''}${result.error ? ` — ${result.error}` : ''}`
    : 'Not run yet.';
  const inputs = resolveInputs(node);
  $('#data-inputs').innerHTML = node.inputs.map((port) => {
    const edge = state.network.edges.find((item) => item.target_node === node.id && item.target_port === port.name);
    return dataCard('inputs', port, inputs[port.name], edge ? `← ${state.network.nodes.find((n) => n.id === edge.source_node)?.label || edge.source_node} · ${edge.source_port}` : 'unconnected', hasOwn(edits.inputs, port.name));
  }).join('') || '<div class="kan-data-empty">No inputs.</div>';
  const outputs = outputValues(node.id);
  $('#data-outputs').innerHTML = node.outputs.map((port) => dataCard('outputs', port, outputs[port.name], 'feeds downstream blocks', hasOwn(edits.outputs, port.name))).join('') || '<div class="kan-data-empty">No outputs.</div>';
}

$('#data-form').addEventListener('change', (event) => {
  const area = event.target.closest('textarea[data-kind]');
  const node = currentNode();
  if (!area || !node) return;
  const text = area.value.trim();
  let value;
  try { value = text ? JSON.parse(text) : null; }
  catch (error) { setStatus(`${area.dataset.name}: invalid JSON (${error.message})`, 'error'); return; }
  editsFor(node.id)[area.dataset.kind][area.dataset.name] = value;
  persistState();
  setStatus(`${area.dataset.name} edited. Play a block to use the custom value.`, 'ok');
  setTimeout(() => { renderData(); applyProtection(); }, 0);
});

$('#data-form').addEventListener('click', (event) => {
  const node = currentNode();
  const button = event.target.closest('button[data-default], button[data-reset]');
  if (!node || !button) return;
  if (button.dataset.default) {
    if (isProtected() || checking || state.running || state.activeNodeId || state.liveNodeId) return;
    const port = node.inputs.find((item) => item.name === button.dataset.default);
    if (port) { port.default = resolveInputs(node)[port.name]; persist(); setStatus('Saved as the default.', 'ok'); }
  } else {
    const [kind, name] = button.dataset.reset.split(':');
    delete editsFor(node.id)[kind][name];
    persistState();
  }
  renderData();
});

$('#play-selected').addEventListener('click', () => { const node = currentNode(); if (node) playNode(node.id); });
$('#step-network').addEventListener('click', stepNetwork);

// The status line describes the open network, so it returns to a baseline whenever the network changes.
function resetStatus() { if (isProtected()) setStatus('Protected: runs only, no edits.', 'ok'); else setStatus('Ready'); }
function setStatus(text, kind = '') { const status = $('#run-status'); status.textContent = text; status.className = `kan-run-status ${kind}`; }

function showSavedStatus() {
  const records = state.run?.nodes || {};
  const failed = state.network.nodes.find((node) => records[node.id]?.status === 'failed');
  const count = state.network.nodes.filter((node) => records[node.id]?.status === 'completed').length;
  if (failed) setStatus(`${failed.label} failed: ${records[failed.id].error}`, 'error');
  else if (state.run?.ok || (count && count === state.network.nodes.length)) setStatus('Last run completed', 'ok');
  else if (count) setStatus(`Last run: ${count}/${state.network.nodes.length} blocks completed`);
  else resetStatus();
}

function showProgress(progress) {
  state.liveNodeId = progress.node_id;
  liveEntries = progress.timeline || [];
  if (view === 'timeline') refreshView();
  const order = executionOrder();
  const step = order.indexOf(progress.node_id) + 1;
  const seconds = progress.elapsed_seconds;
  const elapsed = `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`;
  const detail = progress.message ? ` · ${progress.message}` : '';
  setStatus(`Running ${step}/${order.length}: ${progress.label}${detail} · ${elapsed} elapsed`, 'running');
}

async function pollProgress() {
  const network = state.network;
  const active = state.activeNodeId;
  try {
    if (!network) return;
    const base = `/api/networks/${encodeURIComponent(network.id)}`;
    const progress = await request(`${base}/progress`);
    if (network !== state.network || active !== state.activeNodeId) return;
    if (progress.running) {
      const changed = state.liveNodeId !== progress.node_id;
      showProgress(progress);
      if (changed) render({ inspector: false });
    } else if (state.liveNodeId && !active && !state.running) {
      const saved = await request(`${base}/state`);
      if (network !== state.network) return;
      state.liveNodeId = null;
      liveEntries = [];
      state.run = saved.run;
      state.edits = saved.edits || {};
      render();
      if (Object.keys(state.run?.nodes || {}).length) showSavedStatus();
      else setStatus('Run stopped without a saved result.', 'error');
    }
  } catch (error) {
    if (network && network === state.network) setStatus(`Progress unavailable: ${error.message}`, 'error');
  } finally {
    setTimeout(pollProgress, 2000);
  }
}
setTimeout(pollProgress, 2000);

$('#node-form').addEventListener('submit', (event) => event.preventDefault());
$('#node-form').addEventListener('change', applyNode);
$('#edit-python-in-korecode').addEventListener('click', editPythonInKoreCode);

function applyNode() {
  const node = currentNode();
  if (!node) return;
  const originalId = node.id;
  const originalKind = node.kind;
  const nextId = originalId;
  const nextKind = $('#node-kind').value;
  node.kind = nextKind;
  node.label = $('#node-label').value.trim() || nextId;
  node.code = $('#node-code').value;
  if (nextKind === 'llm' || nextKind === 'agent2') {
    const template = $('#node-prompt-template');
    if (nextKind !== originalKind && !template.value.trim()) template.value = '{prompt}';
    node.config = { prompt_template: template.value, model: $('#node-llm-model').value.trim() };
  } else if (nextKind === 'judge') {
    const threshold = Number.parseFloat($('#node-threshold').value);
    if (!Number.isFinite(threshold) || threshold < 0 || threshold > 1) { setStatus('Pass threshold must be between 0 and 1.', 'error'); return; }
    node.config = { question: $('#node-question').value, threshold, model: $('#node-judge-model').value.trim() };
  } else {
    node.config = {};
  }
  node.inputs = Array.from($('#input-ports').querySelectorAll('input')).map((input, index) => { const name = input.value.trim(); const old = node.inputs[index]; return old && 'default' in old ? { name, default: old.default } : { name }; }).filter((port) => port.name);
  node.outputs = Array.from($('#output-ports').querySelectorAll('input')).map((input) => ({ name: input.value.trim() })).filter((port) => port.name);
  // Drop incompatible output names on type conversion, preserving shared ports.
  if (nextKind !== originalKind && nextKind !== 'python') {
    const names = {
      llm:    ['response', 'prompt', 'model', 'prompt_tokens', 'completion_tokens', 'tokens_per_second'],
      agent2: ['response', 'prompt', 'session_id', 'run_id', 'completion_tokens', 'elapsed_ms'],
      judge:  ['verdict', 'probability', 'threshold', 'question', 'model'],
    };
    node.outputs = node.outputs.filter(port => names[nextKind].includes(port.name));
  }
  const oldExits = node.exits || [];
  const rows = Array.from($('#exit-ports').querySelectorAll('input'));
  const exits = [];
  rows.forEach((input, index) => {
    const name = input.value.trim().replace(/[^A-Za-z0-9_-]+/g, '_');
    if (!name || name === NEXT_EXIT || exits.includes(name)) return;
    exits.push(name);
    if (oldExits[index] && oldExits[index] !== name) (state.network.triggers || []).forEach((item) => { if (item.source_node === node.id && item.name === oldExits[index]) item.name = name; });
  });
  node.exits = exits;
  if (node.kind === 'llm' || node.kind === 'agent2') {
    mergeTemplateInputs(node, node.config.prompt_template);
    if (!node.outputs.some((port) => port.name === 'response')) node.outputs.unshift({ name: 'response' });
  } else if (node.kind === 'judge') {
    mergeTemplateInputs(node, node.config.question, ['prompt', 'response']);
    ['verdict', 'probability'].forEach((name) => { if (!node.outputs.some((port) => port.name === name)) node.outputs.push({ name }); });
  }
  if (nextId !== originalId) state.network.edges.forEach((edge) => { if (edge.source_node === originalId) edge.source_node = nextId; if (edge.target_node === originalId) edge.target_node = nextId; });
  state.selectedNodeId = nextId;
  // Rebuild the inspector only when the port rows no longer match, so focus and clicks on other fields are not lost
  const kindChanged = originalKind !== node.kind;
  const rowNames = (container) => Array.from(container.querySelectorAll('input')).map((input) => input.value.trim()).join('|');
  const inspectorStale = rowNames($('#input-ports')) !== node.inputs.map((port) => port.name).join('|') || rowNames($('#output-ports')) !== node.outputs.map((port) => port.name).join('|') || rowNames($('#exit-ports')) !== node.exits.join('|') || nextId !== originalId;
  if (inspectorStale || kindChanged) { render({ inspector: inspectorStale }); }
  else {
    // Patch in place: rebuilding the canvas on blur would swallow the click that caused the blur
    const article = nodeLayer.querySelector(`[data-node-id="${CSS.escape(node.id)}"]`);
    const label = article?.querySelector('.kan-node-head > span:nth-of-type(2)');
    if (label) label.textContent = node.label;
  }
  pruneEdges();
  persist();
  setStatus('Block updated.', 'ok');
}
function applyOrder(event, final) {
  const node = currentNode();
  if (!node) return;
  const value = Number.parseFloat(event.target.value);
  if (Number.isFinite(value)) node.order = value;
  else if (final) delete node.order;
  else return;
  if (final) event.target.value = node.order ?? executionOrder().indexOf(node.id) + 1;
  render();
  persist();
}
$('#node-order').addEventListener('input', (event) => applyOrder(event, false));
$('#node-order').addEventListener('change', (event) => applyOrder(event, true));
document.querySelectorAll('#node-order ~ .stepper-btns button').forEach((button) => button.addEventListener('click', () => stepNumberInput(button, Number(button.dataset.step))));
$('#node-kind').addEventListener('change', (event) => showKindFields(event.target.value));
function addPort(kind) {
  const ports = currentNode()?.[kind + 's'];
  if (!ports) return;
  let index = ports.length + 1;
  while (ports.some(port => port.name === kind + '_' + index)) index++;
  ports.push({ name: kind + '_' + index });
  persist();
  render();
}
$('#add-input').addEventListener('click', () => addPort('input'));
$('#add-output').addEventListener('click', () => addPort('output'));
$('#add-exit').addEventListener('click', () => { const node = currentNode(); if (node) { ensureNodeShape(node); let n = node.exits.length + 1; while (node.exits.includes(`exit_${n}`)) n++; node.exits.push(`exit_${n}`); persist(); render(); } });
$('#add-node').addEventListener('click', () => { const node = defaultNode($('#new-node-kind').value, state.network.nodes.length); placeInView(node); state.network.nodes.push(node); recentre(); persist(); selectNode(node.id); });
$('#network-title').addEventListener('input', (event) => { if (!state.network) return; state.network.title = event.target.value; const name = document.querySelector('.kan-network-name'); if (name) name.value = event.target.value; });
$('#network-title').addEventListener('change', () => persist({ refreshList: true }));
const history = new EditHistory();
let liveEntries = [];
let saveError = null;
let checking = false;
let view = 'data';

function refreshView() {
  if (!state.network) return;
  if (view === 'blocks') showMatches($('#matches'), state.network.nodes, $('#block-search').value);
  if (view === 'timeline') {
    // A scheduled run replaces the previous run. Local block calls extend it.
    const external = state.liveNodeId && !state.activeNodeId && !state.running;
    showTimeline($('#view-timeline'), state.network, external ? null : state.run, liveEntries);
  }
}
function openView(name) {
  view = name;
  document.querySelectorAll('[data-view]').forEach(button => {
    const active = button.dataset.view === name;
    button.setAttribute('aria-pressed', String(active));
    $('#view-' + button.dataset.view).hidden = !active;
  });
  $('.kan-data').scrollTop = 0;
  refreshView();
  if (name === 'blocks') $('#block-search').select();
}
document.querySelectorAll('[data-view]').forEach(button => button.addEventListener('click', () => openView(button.dataset.view)));
$('#find-block').addEventListener('click', () => openView('blocks'));
$('#block-search').addEventListener('input', refreshView);
$('#block-search').addEventListener('keydown', event => {
  if (event.key === 'Enter') $('#matches button')?.click();
});
$('.kan-data').addEventListener('click', event => {
  const jump = event.target.closest('[data-jump]');
  if (!jump) return;
  selectNode(jump.dataset.jump);
  openView('data');
  const block = nodeLayer.querySelector('.selected');
  if (!block) return;
  if (zoom < 0.75) zoomAt(1);
  graphStage.scrollLeft = (block.offsetLeft + block.offsetWidth / 2) * zoom - graphStage.clientWidth / 2;
  graphStage.scrollTop  = (block.offsetTop + block.offsetHeight / 2) * zoom - graphStage.clientHeight / 2;
  block.querySelector('.kan-node-head > span:last-child').focus({ preventScroll: true });
});

function updateTools() {
  const busy = !state.network || checking || state.running || state.activeNodeId || state.liveNodeId;
  const locked = busy || isProtected();
  $('#undo').disabled = locked || !history.past.length;
  $('#redo').disabled = locked || !history.future.length;
  $('#arrange').disabled = locked || !state.network?.nodes.length;
  $('#validate').disabled = Boolean(busy);
  $('#find-block').disabled = !state.network;
}
function restoreEdit(redo) {
  if (state.dragging || !history.restore(state.network, redo)) return;
  state.pendingOutput = null;
  if (!currentNode()) state.selectedNodeId = null;
  render();
  persist({ refreshList: true });
  setStatus(redo ? 'Edit restored.' : 'Edit undone.', 'ok');
}
$('#undo').addEventListener('click', () => restoreEdit(false));
$('#redo').addEventListener('click', () => restoreEdit(true));
$('#arrange').addEventListener('click', () => {
  const elements = new Map([...nodeLayer.children].map(el => [el.dataset.nodeId, el]));
  if (!arrange(state.network, executionOrder(), elements)) {
    setStatus('Resolve the connection loop before arranging blocks.', 'error');
    return;
  }
  recentre();
  persist();
  $('#zoom-fit').click();
  setStatus('Blocks arranged. Undo restores the previous positions.', 'ok');
});
document.addEventListener('keydown', event => {
  if (!(event.ctrlKey || event.metaKey) || event.altKey || event.defaultPrevented) return;
  const key = event.key.toLowerCase();
  if (key !== 'k' && event.target.closest('input, textarea, select, [contenteditable]')) return;
  const action = key === 'k' ? '#find-block' : key === 'z' ? (event.shiftKey ? '#redo' : '#undo') : key === 'y' ? '#redo' : null;
  if (!action || $(action).disabled) return;
  event.preventDefault();
  $(action).click();
});

// Check a stable draft before clearing the previous run or invoking a tool.
async function validateDraft(explicit = false, node = null) {
  if (!state.network || checking || state.activeNodeId || state.running || state.liveNodeId) return false;
  checking = true;
  const network = state.network;
  applyProtection();
  try {
    await saveChain;
    if (network !== state.network) return false;
    const body = node ? { node, inputs: resolveInputs(node) } : { network };
    const path = node ? '/api/validate-node' : '/api/validate';
    const { issues, ok } = await request(path, { method: 'POST', body: JSON.stringify(body) });
    if (network !== state.network) return false;
    if (saveError) issues.unshift({ severity: 'error', message: saveError });
    showChecks($('#checks'), issues, node?.label);
    if (explicit || !ok || saveError) openView('checks');
    if (!ok || saveError) {
      setStatus('Resolve the errors in Checks before running.', 'error');
      return false;
    }
    if (explicit) setStatus(issues.length ? 'Check the warnings before running.' : 'All checks passed.', 'ok');
    return !state.liveNodeId;
  } catch (error) {
    setStatus(error.message, 'error');
    return false;
  } finally {
    checking = false;
    applyProtection();
  }
}
$('#validate').addEventListener('click', () => validateDraft(true));
updateTools();

let saveChain = Promise.resolve();
let queuedSave = null;
function persist({ refreshList = false, force = false } = {}) {
  if (!state.network || (isProtected() && !force)) return saveChain;
  const snapshot = state.network;
  if (force) history.reset(snapshot);
  else history.capture(snapshot);
  $('#checks').textContent = 'Graph changed. Choose Validate to check again.';
  updateTools();
  refreshView();
  const body = JSON.stringify({ network: snapshot });
  const id = snapshot.id;
  // Saves still waiting in the queue are replaced by the newest snapshot instead of piling up.
  if (queuedSave && queuedSave.snapshot === snapshot) {
    queuedSave.body = body;
    queuedSave.refreshList ||= refreshList;
    return saveChain;
  }
  const job = { snapshot, body, refreshList };
  queuedSave = job;
  saveChain = saveChain.then(async () => {
    if (queuedSave === job) queuedSave = null;
    try {
      const withBase = `${job.body.slice(0, -1)},"base_updated_at":${JSON.stringify(snapshot.updated_at ?? null)}}`;
      const saved = await request(`/api/networks/${encodeURIComponent(id)}`, { method: 'PUT', body: withBase });
      snapshot.updated_at = saved.network.updated_at;
      if (state.network === snapshot) saveError = null;
      if (job.refreshList) await loadList();
    } catch (error) {
      if (snapshot === state.network) {
        saveError = 'Auto-save failed: ' + error.message;
        setStatus(saveError, 'error');
      }
    }
  });
  return saveChain;
}
$('#new-network').addEventListener('click', async () => { try { const { network } = await request('/api/networks', { method: 'POST', body: JSON.stringify({ title: 'Untitled network' }) }); await loadNetwork(network.id); setStatus('New network created. Rename it in the title field.', 'ok'); } catch (error) { setStatus(error.message, 'error'); } });
$('#duplicate-network').addEventListener('click', async () => { if (!state.network) return; try { const { network } = await request(`/api/networks/${encodeURIComponent(state.network.id)}/duplicate`, { method: 'POST' }); await loadNetwork(network.id); setStatus(`Duplicated as ${network.title}.`, 'ok'); } catch (error) { setStatus(error.message, 'error'); } });
$('#delete-network').addEventListener('click', async () => { if (!state.network || !await kcuiConfirm('Delete network', `Delete ${state.network.title}?`, { confirmLabel: 'Delete' })) return; try { await request(`/api/networks/${encodeURIComponent(state.network.id)}`, { method: 'DELETE' }); state.network = null; const networks = await loadList(); if (networks[0]) await loadNetwork(networks[0].id); } catch (error) { setStatus(error.message, 'error'); } });
$('#run-network').addEventListener('click', async () => {
  if (!await validateDraft()) return;
  const order = executionOrder();
  if (!order.length && !state.network.nodes.length) { setStatus('Add a block before running the network.', 'error'); return; }
  if (order.length < state.network.nodes.length) { setStatus('This network contains a connection loop; remove it before running.', 'error'); return; }
  const started = performance.now();
  state.run = { nodes: {}, timeline: [] };
  openView('timeline');
  state.edits = {};
  persistState();
  state.running = true;
  const button = $('#run-network');
  try {
    for (const [index, nodeId] of order.entries()) {
      // A named exit may already have executed this block and its next chain.
      const record = state.run.nodes[nodeId];
      if (record?.status === 'completed') continue;
      if (record) { setStatus(`Network stopped: ${record.error || record.status}`, 'error'); return; }
      const progress = `${index + 1}/${order.length}`;
      button.textContent = `Running ${progress}`;
      state.selectedNodeId = nodeId;
      if (!await playNode(nodeId, `${progress}: `)) return;
    }
    const seconds = ((performance.now() - started) / 1000).toFixed(1);
    setStatus(`Network completed: ${order.length}/${order.length} blocks in ${seconds}s`, 'ok');
  } finally {
    state.running = false;
    button.textContent = 'Run network';
    render();
  }
});

loadList().then((networks) => {
  const requested = new URLSearchParams(window.location.search).get('network_id');
  if (requested) {
    if (!networks.some((network) => network.id === requested)) throw new Error('Requested network not found.');
    return loadNetwork(requested);
  }
  let last = null;
  try { last = localStorage.getItem('kan.lastNetwork'); } catch { /* storage unavailable */ }
  const pick = networks.find((n) => n.id === last) || networks[0];
  return pick ? loadNetwork(pick.id) : null;
}).catch((error) => setStatus(error.message, 'error'));

// Fonts and window size change port positions after the first render
function refreshGeometry() {
  // Replacing the inspector on resize loses uncommitted input and keyboard focus.
  if (!state.network || state.dragging) return;
  edgeLayer.replaceChildren();
  drawEdges();
  fitLayers();
}
document.fonts?.ready.then(refreshGeometry);
let resizeTimer = null;
new ResizeObserver(() => {
  clearTimeout(resizeTimer);
  resizeTimer = setTimeout(refreshGeometry, 120);
}).observe(graphStage);

$('#delete-node').addEventListener('click', async () => {
  const node = currentNode();
  if (!node || !await kcuiConfirm('Delete block', `Delete ${node.label}?`, { confirmLabel: 'Delete' })) return;
  const network = state.network;
  network.nodes = network.nodes.filter((item) => item.id !== node.id);
  network.triggers = (network.triggers || []).filter((item) => item.source_node !== node.id && item.target_node !== node.id);
  network.edges = network.edges.filter((edge) => edge.source_node !== node.id && edge.target_node !== node.id);
  // Node IDs are unique. Retain the last run so undo can reveal its values again.
  state.selectedNodeId = null;
  render();
  persist();
});

initWorkspaceLayouts();
