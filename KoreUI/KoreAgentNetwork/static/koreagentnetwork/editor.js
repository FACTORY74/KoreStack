// History is local to the open definition. Never rewind the server revision,
// protection, execution results or real-world actions taken by blocks.
function snapshot({ title, nodes, edges, triggers = [] }) {
  return JSON.stringify({ title, nodes, edges, triggers });
}

export class EditHistory {
  past = [];
  future = [];

  reset(network) {
    this.current = snapshot(network);
    this.past.length = this.future.length = 0;
  }

  capture(network) {
    const next = snapshot(network);
    if (next === this.current) return;
    this.past.push(this.current);
    if (this.past.length > 50) this.past.shift();
    this.future.length = 0;
    this.current = next;
  }

  restore(network, redo) {
    const from = redo ? this.future : this.past;
    const to   = redo ? this.past : this.future;
    if (!from.length) return false;
    to.push(this.current);
    this.current = from.pop();
    // Retain object identity so queued saves update the same revision.
    Object.assign(network, JSON.parse(this.current));
    return true;
  }
}

// Give each block a column beyond every data and trigger predecessor.
// Execution rank breaks ties without changing the saved execution order.
export function arrange(network, order, elements) {
  if (order.length !== network.nodes.length) return false;
  const nodes = new Map(network.nodes.map(node => [node.id, node]));
  const depth = new Map();
  const links = [...network.edges, ...(network.triggers || [])];
  const columns = [];
  for (const id of order) {
    const level = depth.get(id) || 0;
    (columns[level] ||= []).push(id);
    for (const link of links) {
      if (link.source_node !== id || !link.target_node) continue;
      depth.set(link.target_node, Math.max(level + 1, depth.get(link.target_node) || 0));
    }
  }
  let x = 0;
  for (const column of columns) {
    let y = 0, width = 0;
    for (const id of column) {
      const element = elements.get(id);
      nodes.get(id).position = { x, y };
      width = Math.max(width, element.offsetWidth);
      y += element.offsetHeight + 72;
    }
    x += width + 130;
  }
  return true;
}

function row(id, title, detail, status = '') {
  const item = document.createElement(id ? 'button' : 'div');
  if (id) {
    item.type = 'button';
    item.dataset.jump = id;
  }
  item.className = 'kan-entry';
  item.dataset.status = status;
  const heading = document.createElement('strong');
  const caption = document.createElement('span');
  heading.textContent = title;
  caption.textContent = detail;
  item.append(heading, caption);
  return item;
}

export function showMatches(container, nodes, query) {
  const terms = query.toLowerCase().trim().split(/\s+/);
  const rows = [];
  for (const node of nodes) {
    const ports = [...node.inputs, ...node.outputs].map(p => p.name);
    const text = [node.id, node.label, node.kind, ...ports, ...node.exits].join(' ').toLowerCase();
    if (terms.every(term => text.includes(term))) {
      rows.push(row(node.id, node.label, [node.kind, ...ports].join(' · ')));
    }
  }
  container.replaceChildren(...(rows.length ? rows : ['No matching blocks.']));
}

export function showChecks(container, issues, label) {
  const rows = issues.map(issue => row(issue.node_id, [issue.severity, issue.label].filter(Boolean).join(' · '),
                                       issue.message, issue.severity));
  container.replaceChildren(...(rows.length ? rows : [label ? label + ' passed its checks.' : 'All checks passed.']));
}

// Bars share one clock. Nested invocations overlap, so totals use the span
// instead of adding the time a parent spent waiting for its children.
export function showTimeline(container, network, run, live) {
  const records = run?.nodes || {};
  const labels  = new Map(network.nodes.map(node => [node.id, node.label]));
  const entries = [...(run?.timeline || []), ...live];
  const seen    = new Set(entries.map(entry => entry.node_id));
  for (const [id, record] of Object.entries(records)) {
    if (!seen.has(id)) entries.push({ ...record, node_id: id });
  }
  if (!entries.length) {
    container.textContent = 'Run a block to see its timing and result here.';
    return;
  }
  const start = entries.find(entry => entry.started_ms)?.started_ms || 0;
  let end = 0;
  const bars = entries.map(entry => {
    const offset = entry.started_ms ? Math.max(0, entry.started_ms - start) : end;
    const length = entry.status === 'running' ? Math.max(0, Date.now() - entry.started_ms) : (entry.elapsed_seconds || 0) * 1000;
    end = Math.max(end, offset + length);
    return { entry, offset, length };
  });
  const rows = bars.map(({ entry, offset, length }) => {
    const id = entry.node_id;
    const detail = [entry.status, (length / 1000).toFixed(3) + 's', entry.error].filter(Boolean).join(' · ');
    const item = row(labels.has(id) ? id : null, entry.label || labels.get(id) || id, detail, entry.status);
    const bar = document.createElement('i');
    bar.style.marginLeft = (100 * offset / (end || 1)) + '%';
    bar.style.width      = (100 * length / (end || 1)) + '%';
    item.append(bar);
    return item;
  });
  const summary = document.createElement('p');
  summary.textContent = entries.length + ' entries · ' + (end / 1000).toFixed(2) + 's span';
  container.replaceChildren(summary, ...rows);
}
