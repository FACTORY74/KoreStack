import { initServiceShell } from '/ui-elements/assets/js/chrome.js';

initServiceShell({
  currentService: 'koreagentlab',
  appBarOptions:  { brandLabel: 'KoreAgentLab', overline: 'Tool testing' },
});

const $ = id => document.getElementById(id);
let selected = '';
let active   = null;
let latest   = null;
let revision = 0;
let tests    = {};

function configure() {
  const fixed = $('suite').value === 'execution';
  $('target-field').hidden = !fixed;
  for (const input of [$('count'), $('seed')]) {
    input.disabled = fixed;
    input.closest('label').hidden = fixed;
  }
  $('run').textContent = fixed && $('target').value ? 'Run test' : 'Run batch';
  $('preview').textContent = fixed
    ? tests[$('target').value] || 'Predefined prompts run real tools in a temporary workspace. Each result is checked.'
    : 'Generate prompts from recent news. No tool calls execute in this mode.';
}

function node(tag, text) {
  const el = document.createElement(tag);
  el.textContent = text;
  return el;
}

function showCases() {
  const host = $('cases');
  const open = new Set([...host.querySelectorAll('details[open]')].map(el => el.dataset.key));
  host.replaceChildren();
  for (const [index, c] of (latest?.cases || []).entries()) {
    if ($('review').checked && c.status !== 'review') continue;
    const row     = document.createElement('details');
    const summary = document.createElement('summary');
    const badge   = node('strong', c.status === 'pending' ? c.stage : c.status);
    badge.className = c.status;
    row.dataset.key = latest.history.find(b => !selected || b.id === Number(selected)).id + '-' + index;
    row.open = open.has(row.dataset.key);
    summary.append(badge);
    if (c.fixed) {
      summary.append(node('code', c.target));
      if (c.execution) summary.append(node('strong', c.execution.verified ? 'Verified' :
        c.execution.ran ? 'Result failed' : 'Not run'));
    }
    summary.append(c.prompt || c.story?.headline || c.target);
    row.append(summary, node('p', [c.skill, c.target, c.reason].filter(Boolean).join(' · ')));
    if (c.prompt && c.story) row.append(node('p', 'News — ' + c.story.headline));
    if (c.assessment && c.status !== 'skipped') row.append(node('p', 'Prompt check — ' + c.assessment));
    if (c.execution) {
      row.append(node('p', 'Execution ? ' + c.execution.detail));
      if (c.execution.arguments) row.append(node('pre', JSON.stringify(c.execution.arguments, null, 2)));
    }
    if (c.scores) {
      const scores = Object.entries(c.scores).sort((a,b) => b[1] - a[1])
        .map(([name, score]) => (score * 100).toFixed(1).padStart(5) + '%  ' + name);
      row.append(node('p', 'Offered — ' + (c.offered.join(', ') || 'none')),
                 node('p', 'Requested — ' + ((c.proposed?.join(', ') ?? 'not probed') || 'none')),
                 node('pre', 'Threshold ' + c.threshold * 100 + '%\n' + scores.join('\n')));
    }
    for (const [stage, u] of Object.entries(c.usage || {})) {
      row.append(node('p', [stage, u.model, u.tokens + ' tokens', u.seconds + 's'].join(' · ')));
    }
    host.append(row);
  }
  if (!host.children.length) host.textContent = $('review').checked ? 'No flagged prompts.' : 'No cases yet.';
}

function render(report) {
  latest = report;
  active = report.history.find(b => ['running', 'stopping'].includes(b.status));
  $('run').disabled  = Boolean(active) || !Object.keys(tests).length;
  $('stop').disabled = active?.status !== 'running';
  $('history').replaceChildren(...report.history.map(b =>
    new Option('#' + b.id + ' · ' + b.created + ' UTC · ' + b.status, b.id)));
  if (selected) $('history').value = selected;
  const batch = report.history.find(b => b.id === Number($('history').value));
  const fixed = batch?.suite === 'execution';
  const ran   = report.cases.filter(c => c.execution?.ran).length;
  const valid = report.cases.filter(c => c.execution?.verified).length;
  const count = status => report.cases.filter(c => c.status === status).length;
  const total = count('pass') + count('review');
  const hits  = report.cases.filter(c => ['pass', 'review'].includes(c.status) &&
    (batch.probe ? c.proposed : c.offered)?.includes(c.target)).length;
  const rate  = total ? Math.round(count('pass') / total * 100) + '% exact' : 'No score yet';
  const score = fixed
    ? [valid + '/' + total + ' verified', ran + ' executed', hits + ' requested']
    : [hits + '/' + total + ' target hits'];
  const done  = total + count('error') + count('skipped');
  $('summary').textContent = batch ? [
    done + '/' + batch.requested + ' done', ...score, rate,
    count('review') + ' review', count('skipped') + ' skipped',
    count('error') + ' errors', ...(fixed ? [] : ['seed ' + batch.seed]),
  ].join(' · ') : 'Run a batch to begin';
  $('error').textContent = batch?.error || '';
  $('mode').textContent  = fixed ? 'All execution batches' : batch ? 'Screened batches · ' + (batch.probe ? 'Proposed calls' : 'Selection only') : '';
  $('tools').replaceChildren();
  for (const t of report.tools) {
    const tr = document.createElement('tr');
    const hits = fixed ? t.verified : batch.probe ? t.requested : t.offered;
    for (const value of [t.name, t.tested, t.offered, batch.probe ? t.requested : '—',
                         fixed ? t.ran : '?', fixed ? t.verified : '?', t.tested - hits, batch.probe ? t.unexpected : '—']) tr.append(node('td', value));
    $('tools').append(tr);
  }
  showCases();
}

async function request(path, options) {
  const response = await fetch(path, options);
  const data     = await response.json();
  if (!response.ok) throw Error(JSON.stringify(data.detail));
  return data;
}

async function refresh() {
  const version = ++revision;
  try {
    const report = await request('/api/report' + (selected ? '?batch=' + selected : ''));
    if (version === revision) render(report);
  } catch (error) { $('error').textContent = error.message; }
}

$('controls').onsubmit = async event => {
  event.preventDefault();
  $('run').disabled = true;
  try {
    const mode = $('suite').value;
    const body = mode === 'execution'
      ? { suite: 'execution', target: $('target').value || null }
      : { suite: 'news', count: Number($('count').value), probe: mode === 'proposal' };
    if (body.suite === 'news' && $('seed').value) body.seed = Number($('seed').value);
    await request('/api/batches', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(body) });
    selected = '';
    await refresh();
  } catch (error) {
    $('run').disabled = false;
    $('error').textContent = error.message;
  }
};
$('stop').onclick = async () => {
  try {
    await request('/api/batches/' + active.id + '/stop', { method: 'POST' });
    await refresh();
  } catch (error) { $('error').textContent = error.message; }
};
$('review').onchange  = showCases;
$('history').onchange = () => { selected = $('history').value; refresh(); };
$('suite').onchange = $('target').onchange = configure;
try {
  tests = await request('/api/tests');
  const names = Object.keys(tests);
  $('target').replaceChildren(new Option('All tools (' + names.length + ')', ''), ...names.map(name => new Option(name, name)));
  configure();
  await refresh();
} catch (error) { $('error').textContent = error.message; }
setInterval(() => { if (active && !document.hidden) refresh(); }, 2500);
