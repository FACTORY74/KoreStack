const SHELL_MODULE_URL = '/ui-elements/assets/js/chrome.js';

const SERVICE_KEY_BY_SLUG = {
  koreagent: 'koreagent',
  korellm: 'korellm',
  korechat: 'korechat',
  koredatagateway: 'koredata',
  koredocs: 'koredocs',
  korecode: 'korecode',
  korecomms: 'korecomms',
  koreliveweb: 'koreliveweb',
  korecron: 'korecron',
  koretest2: 'koretest',
  koreunittest: 'koretest',
  koreagentnetwork: 'koreagentnetwork',
};

const STATE_COLOR = {
  up: 'success',
  starting: 'warning',
  down: 'danger',
};

function readBootstrap() {
  const node = document.getElementById('stack-bootstrap');
  if (!node) return {};
  try {
    return JSON.parse(node.textContent || '{}');
  } catch (_error) {
    return {};
  }
}

const bootstrap = readBootstrap();
let current = bootstrap.snapshot || { stack: { metrics: {} }, services: [] };
let chromeApi = null;
let refreshTimer = null;
let llmPending = false;

function suiteUrlsStorageKey() {
  return chromeApi?.KCUI_STORAGE_KEYS?.suiteUrls || 'kore.suite-urls';
}

function setText(node, value) {
  if (node) node.textContent = value;
}

function setValueById(id, value) {
  setText(document.getElementById(id), value);
}

function setSuiteUrls(urls) {
  try {
    localStorage.setItem(suiteUrlsStorageKey(), JSON.stringify(urls));
  } catch (_error) {
  }
}

function suiteUrlsFromSnapshot(snapshot) {
  const urls = { korestack: `${window.location.origin}/` };
  if (bootstrap.suiteUrls?.korellm) urls.korellm = bootstrap.suiteUrls.korellm;
  for (const service of snapshot.services || []) {
    const key = SERVICE_KEY_BY_SLUG[service.slug];
    urls[service.slug] = service.url;
    if (key && (key === service.slug || !(snapshot.services || []).some((other) => other.slug === key))) urls[key] = service.url;
  }
  return urls;
}

function stateForService(service) {
  if (service.readiness === 'ready') return 'up';
  if (service.readiness === 'degraded') return 'degraded';
  if (service.readiness === 'starting') return 'starting';
  if (service.readiness === 'unready') return 'unready';
  if (service.readiness === 'reachable') return 'reachable';
  return service.reachable ? 'up' : (service.running ? 'starting' : 'down');
}

function stateLabel(service) {
  if (service.readiness === 'ready') return 'Ready';
  if (service.readiness === 'degraded') return 'Degraded';
  if (service.readiness === 'starting') return 'Starting';
  if (service.readiness === 'unready') return 'Not ready';
  if (service.readiness === 'reachable') return 'Reachable';
  return service.reachable ? 'Running' : (service.running ? 'Starting' : 'Stopped');
}

function initServicePanelIcons() {
  if (!chromeApi?.resolveIcon || !chromeApi?.SUITE_ICONS) return;
  for (const row of document.querySelectorAll('[data-service-card]')) {
    const serviceKey = SERVICE_KEY_BY_SLUG[row.dataset.serviceCard];
    const glyph = row.querySelector('.service-banner-icon');
    if (!serviceKey || !glyph) continue;
    const iconHtml = chromeApi.resolveIcon(chromeApi.SUITE_ICONS, serviceKey, chromeApi.KCUI_ICON_SIZE_LG);
    if (iconHtml) glyph.innerHTML = iconHtml;
  }
}

function initServiceActionIcons() {
  if (!chromeApi?.resolveIcon || !chromeApi?.ACTION_ICONS) return;
  for (const iconNode of document.querySelectorAll('[data-action-icon]')) {
    const action = iconNode.dataset.actionIcon;
    const iconHtml = chromeApi.resolveIcon(chromeApi.ACTION_ICONS, action, chromeApi.KCUI_ICON_SIZE_SM);
    if (iconHtml) iconNode.innerHTML = iconHtml;
  }
}

function updateCard(service) {
  const card = document.querySelector(`[data-service-card="${service.slug}"]`);
  if (!card) return;
  const state = stateForService(service);
  card.classList.remove('up', 'degraded', 'reachable', 'starting', 'unready', 'down');
  card.classList.add(state);

  const stateTag = card.querySelector('[data-field="state"]');
  setText(stateTag, stateLabel(service));
  const stateBadge = card.querySelector('[data-field="status-badge"]');
  if (stateBadge) {
    stateBadge.classList.remove(
      'service-badge--up',
      'service-badge--degraded',
      'service-badge--reachable',
      'service-badge--starting',
      'service-badge--unready',
      'service-badge--down',
    );
    stateBadge.classList.add(`service-badge--${state}`);
  }

  const urlLink = card.querySelector('[data-field="url"]');
  if (urlLink) {
    urlLink.textContent = service.url;
    urlLink.href = service.url;
  }

  const host = card.querySelector('[data-field="host"]');
  if (host) {
    host.textContent = String(service.url || '').replace(/^https?:\/\//i, '');
  }
}

function applySnapshot(next) {
  current = next;
  const urls = suiteUrlsFromSnapshot(next);
  let previous = null;
  try {
    previous = localStorage.getItem(suiteUrlsStorageKey());
  } catch (_error) {
  }
  setSuiteUrls(urls);
  if (previous !== JSON.stringify(urls) && typeof window._refreshTopbar === 'function') {
    window._refreshTopbar(urls);
  }

  const metrics = next.stack?.metrics || {};
  setValueById('stack-running-value', `${metrics.running ?? 0} / ${metrics.selected ?? 0}`);
  setValueById('stack-ready-value', String(metrics.ready ?? 0));
  setValueById('stack-degraded-value', String(metrics.degraded ?? 0));
  setValueById('stack-reachable-value', String(metrics.reachable ?? 0));
  setValueById('stack-dashboard-value', window.location.href);
  setValueById('stack-ui-value', next.stack?.uiElementsMounted ? 'available' : 'missing');

  if (!next.stack?.uiElementsMounted) {
    console.warn('[KoreStack] Shared UI assets are not mounted from UIElements. Using local fallback shell.');
  }

  for (const service of next.services || []) {
    updateCard(service);
  }
}

async function discoverLLM() {
  // Older dashboards can lack the service row even after the suite config changes.
  if (window.__koreSuiteUrls?.korellm) return window.__koreSuiteUrls.korellm;
  const agent = bootstrap.suiteUrls?.koreagent || current.services?.find(row => row.slug === 'koreagent')?.url;
  for (const base of [location.origin, agent].filter(Boolean)) {
    try {
      const response = await fetch(new URL('/suite-config.js', base), { cache: 'no-store', signal: AbortSignal.timeout(3000) });
      if (!response.ok) continue;
      const source = await response.text();
      const json = source.match(/^\s*window\.__koreSuiteUrls\s*=\s*(\{.*\});?\s*$/s);
      const url = json && JSON.parse(json[1]).korellm;
      if (url && /^https?:$/.test(new URL(url).protocol)) return new URL('/ui', url).href;
    } catch {
      // Not all dashboard versions serve the shared config.
    }
  }
}

let nextDiscovery = 0;
async function refreshLLM() {
  const link = document.getElementById('llm-url');
  if (!link || llmPending) return;
  llmPending = true;
  const body = document.getElementById('llm-body');
  const status = document.getElementById('llm-status');
  try {
    const service = current.services?.find(row => row.slug === 'korellm');
    let target = service?.url || link.getAttribute('href') || bootstrap.suiteUrls?.korellm;
    if (!target && Date.now() >= nextDiscovery) {
      nextDiscovery = Date.now() + 60000;
      target = await discoverLLM();
      if (target) {
        bootstrap.suiteUrls = { ...bootstrap.suiteUrls, korellm: target };
        applySnapshot(current);
      }
    }
    if (!target) return;
    link.href = new URL('/ui', target);
    document.getElementById('llm-region').hidden = false;
    const url = new URL('/api/activity?seconds=900', link.href);
    const response = await fetch(url, { cache: 'no-store', signal: AbortSignal.timeout(5000) });
    if (!response.ok) throw new Error();
    const { provider, models, active, concurrency, queue, today, paused, warning } = await response.json();
    setValueById('llm-provider', provider);
    setValueById('llm-chat', models.chat || 'Not configured');
    setValueById('llm-decision', models.decision || 'Same as chat');
    setValueById('llm-active', `${active.length} / ${concurrency}`);
    setValueById('llm-waiting', queue.length);
    setValueById('llm-calls', today.calls.toLocaleString());
    setValueById('llm-tokens', today.tokens.toLocaleString());
    setValueById('llm-utilisation', `${(today.utilisation * 100).toFixed(1)}%`);
    status.textContent = [paused ? 'Background paused (P3–4)' : 'Queue running', warning].filter(Boolean).join(' · ');
    status.classList.toggle('is-warning', Boolean(paused || warning));
    body.hidden = false;
  } catch {
    status.textContent = 'Activity unavailable';
    status.classList.add('is-warning');
    body.hidden = true;
  } finally {
    llmPending = false;
  }
}

async function refresh() {
  try {
    const response = await fetch('/status', { cache: 'no-store' });
    if (!response.ok) return;
    applySnapshot(await response.json());
    void refreshLLM();
  } catch (_error) {
    console.warn('[KoreStack] Status refresh failed.');
  }
}

function showNotice(card, message, tone) {
  if (!card) return;
  let notice = card.querySelector('.service-notice');
  if (!notice) {
    notice = document.createElement('div');
    notice.className = 'service-notice';
    card.appendChild(notice);
  }
  notice.textContent = message;
  notice.dataset.tone = tone || '';
  notice.classList.add('is-visible');
  clearTimeout(notice._timer);
  notice._timer = window.setTimeout(() => notice.classList.remove('is-visible'), chromeApi?.KCUI_TRANSIENT_NOTICE_MS || 4000);
}

async function serviceAction(service, action) {
  const buttons = document.querySelectorAll(`[data-service="${service}"]`);
  const card = document.querySelector(`[data-service-card="${service}"]`);
  buttons.forEach((button) => { button.disabled = true; });
  try {
    const response = await fetch(`/api/services/${service}/${action}`, { method: 'POST' });
    const result = response.ok ? await response.json().catch(() => null) : null;
    if (!response.ok) {
      showNotice(card, `Action failed (${response.status})`, 'error');
      return;
    }
    await refresh();
    if (action === 'stop') {
      showNotice(card, 'Stopped', 'warn');
    } else if (action === 'start' || action === 'restart') {
      showNotice(card, result?.reachable ? 'Reachable' : 'Starting - check logs', result?.reachable ? 'ok' : 'warn');
    }
  } catch (_error) {
    showNotice(card, 'Action failed', 'error');
  } finally {
    window.setTimeout(() => buttons.forEach((button) => { button.disabled = false; }), chromeApi?.KCUI_SHORT_DELAY_MS || 300);
  }
}

function wireControls() {
  for (const button of document.querySelectorAll('[data-service][data-action]')) {
    button.addEventListener('click', () => serviceAction(button.dataset.service, button.dataset.action));
  }
}

function startRefreshLoop() {
  if (refreshTimer !== null) return;
  refreshTimer = window.setInterval(() => {
    if (document.visibilityState === 'visible') {
      refresh();
    }
  }, chromeApi?.KCUI_POLL_MS || 2000);
}

async function initChrome() {
  try {
    chromeApi = await import(SHELL_MODULE_URL);
    setSuiteUrls(bootstrap.suiteUrls || {});
    chromeApi.initTopbar({ currentService: 'korestack', urls: bootstrap.suiteUrls || {} });
    chromeApi.initAppBar({
      currentService: 'korestack',
      overline: 'Landing page & Config',
      brandLabel: 'KoreStack',
      brandIcon: 'korestack',
      chips: bootstrap.chips || [],
    });
    initServicePanelIcons();
    initServiceActionIcons();
    window._refreshTopbar = (urls) => {
      chromeApi.initTopbar({ currentService: 'korestack', urls });
      initServicePanelIcons();
      initServiceActionIcons();
    };
  } catch (_error) {
    console.warn('[KoreStack] Shared UI shell could not be loaded. Falling back to local landing-page styling.', _error);
  }
}

wireControls();
applySnapshot(current);
void refreshLLM();
startRefreshLoop();
document.addEventListener('visibilitychange', () => {
  if (document.visibilityState === 'visible') {
    refresh();
  }
});
void initChrome();
