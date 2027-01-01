import { createTemplateCatalog, templateForRoute } from './endpoints.templates.js';

const SHELL_MODULE_URL = '/ui-elements/assets/js/chrome.js';

function readBootstrap() {
  const node = document.getElementById('endpoint-bootstrap');
  if (!node) return {};
  try {
    return JSON.parse(node.textContent || '{}');
  } catch (_error) {
    return {};
  }
}

const bootstrap = readBootstrap();
let catalog = bootstrap.catalog || { services: [], stats: {} };
let chromeApi = null;
let selected = null;
let templateCatalog = createTemplateCatalog(catalog);
let selectedTemplateBody = '';
let selectedTemplateText = '';

function escHtml(value) {
  return String(value ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function $(id) {
  return document.getElementById(id);
}

function setText(id, value) {
  const node = $(id);
  if (node) node.textContent = value;
}

function safeSummary(route) {
  return route.summary || route.description || '';
}

function routeUrl(service, route) {
  return `${service.base_url}${route.path}`;
}

function allRoutes() {
  const rows = [];
  for (const service of catalog.services || []) {
    const routes = service.manifest?.routes || [];
    for (const route of routes) {
      rows.push({ service, route });
    }
  }
  return rows;
}

function matchesFilters(service, route) {
  if (!service.reachable && !$('show-unreachable').checked) return false;
  if (route.kind === 'asset' && !$('show-assets').checked) return false;
  if (!route.include_in_schema && route.kind !== 'asset' && !$('show-hidden').checked) return false;

  const serviceFilter = $('service-filter').value;
  if (serviceFilter && serviceFilter !== service.key) return false;

  const needle = ($('route-search').value || '').trim().toLowerCase();
  if (!needle) return true;

  const haystack = [
    service.label,
    service.key,
    route.path,
    route.methods.join(','),
    safeSummary(route),
    route.kind,
  ].join(' ').toLowerCase();
  return haystack.includes(needle);
}

function renderServiceFilter() {
  const select = $('service-filter');
  const current = select.value;
  const options = ['<option value="">All services</option>'];
  for (const service of catalog.services || []) {
    options.push(`<option value="${escHtml(service.key)}">${escHtml(service.label)}</option>`);
  }
  select.innerHTML = options.join('');
  select.value = current;
}

function renderCatalogMeta() {
  const visible = allRoutes().filter(({ service, route }) => matchesFilters(service, route)).length;
  const summary = `${visible} visible routes across ${catalog.stats.reachable_count || 0}/${catalog.stats.service_count || 0} reachable services`;
  $('catalog-meta').textContent = summary;
  setText('endpoint-service-count', String(catalog.stats.service_count || 0));
  setText('endpoint-reachable-count', String(catalog.stats.reachable_count || 0));
  setText('endpoint-route-count', String(catalog.stats.route_count || 0));
}

function renderCatalog() {
  renderServiceFilter();
  renderCatalogMeta();

  const root = $('endpoint-list');
  const parts = [];

  for (const service of catalog.services || []) {
    const routes = (service.manifest?.routes || []).filter((route) => matchesFilters(service, route));
    if (!routes.length && (service.reachable || !$('show-unreachable').checked)) continue;

    parts.push(`
      <section class="endpoint-service">
        <div class="endpoint-service-header">
          <div>
            <h2>${escHtml(service.label)}</h2>
            <p>${escHtml(service.base_url)}</p>
          </div>
          <span class="kcui-tag kcui-tag--${service.reachable ? 'success' : 'danger'}">${service.reachable ? `${service.route_count} routes` : escHtml(service.error || 'offline')}</span>
        </div>
    `);

    if (!service.reachable) {
      parts.push(`<div class="endpoint-service-error">${escHtml(service.error || 'Service not reachable.')}</div></section>`);
      continue;
    }

    for (const route of routes) {
      const key = `${service.key}|${route.path}|${route.methods.join(',')}`;
      const selectedClass = selected?.key === key ? ' is-selected' : '';
      parts.push(`
        <a class="endpoint-row${selectedClass}" data-route-key="${escHtml(key)}" href="${escHtml(routeUrl(service, route))}">
          <span class="endpoint-methods">${escHtml(route.methods.join(', '))}</span>
          <span class="endpoint-path">
            <span>${escHtml(route.path)}</span>
            <span class="endpoint-summary">${escHtml(safeSummary(route))}</span>
          </span>
          <span class="endpoint-kind">${escHtml(route.kind)}</span>
        </a>
      `);
    }
    parts.push('</section>');
  }

  root.innerHTML = parts.join('');
  for (const node of root.querySelectorAll('[data-route-key]')) {
    node.addEventListener('click', (event) => {
      if (!event.metaKey && !event.ctrlKey && event.button === 0) {
        event.preventDefault();
        const [serviceKey, path, methods] = node.dataset.routeKey.split('|');
        const service = (catalog.services || []).find((item) => item.key === serviceKey);
        const route = service?.manifest?.routes?.find((item) => item.path === path && item.methods.join(',') === methods);
        if (service && route) {
          selectRoute(service, route);
        }
      }
    });
  }
}

function setMethodOptions(methods) {
  const select = $('request-method');
  select.innerHTML = methods.map((method) => `<option value="${method}">${method}</option>`).join('');
}

function renderParamHints(route) {
  const parts = [];
  if (route.path_params.length) {
    parts.push(`Path: ${route.path_params.map((item) => `<code>{${item.name}}</code>`).join(' ')}`);
  }
  if (route.query_params.length) {
    parts.push(`Query: ${route.query_params.map((item) => `<code>${item.name}</code>`).join(' ')}`);
  }
  if (route.body_params.length) {
    parts.push(`Body: ${route.body_params.map((item) => `<code>${item.name}</code>`).join(' ')}`);
  }
  $('param-hints').innerHTML = parts.join(' | ') || 'No declared parameters.';
}

function buildBodyTemplate(service, route) {
  return templateForRoute(templateCatalog, service, route);
}

function renderBodyTemplate(template) {
  selectedTemplateBody = template.bodyText || '';
  selectedTemplateText = template.templateText || template.bodyText || '';
  $('template-body').textContent = selectedTemplateText || 'No body template for this endpoint.';
  $('template-meta').textContent = template.summary || 'No body parameters declared for this endpoint.';
  $('template-reset').disabled = !selectedTemplateBody;
}

function withQueryParams(url, params) {
  if (!params || typeof params !== 'object') return url;
  const next = new URL(url, window.location.origin);
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined || value === null || value === '') continue;
    next.searchParams.set(key, String(value));
  }
  return next.toString();
}

function withPathParams(url, params) {
  if (!params || typeof params !== 'object') return url;
  let next = String(url);
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined || value === null || value === '') continue;
    const token = `{${key}}`;
    next = next.replaceAll(token, encodeURIComponent(String(value)));
  }
  // Manifest data can omit path param declarations; keep the URL runnable.
  next = next.replace(/\{[^}]+\}/g, 'example');
  return next;
}

function hasRequestBody(method) {
  return method === 'POST' || method === 'PUT' || method === 'PATCH';
}

function parseBodyHints(bodyText) {
  const raw = String(bodyText || '').trim();
  if (!raw) return null;

  let parsed;
  try {
    parsed = JSON.parse(raw);
  } catch {
    return null;
  }
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return null;

  const pathParams = parsed.path_params && typeof parsed.path_params === 'object' && !Array.isArray(parsed.path_params)
    ? parsed.path_params
    : null;
  const queryParams = parsed.query_params && typeof parsed.query_params === 'object' && !Array.isArray(parsed.query_params)
    ? parsed.query_params
    : null;

  if (!pathParams && !queryParams) return null;
  return { pathParams, queryParams };
}

function urlWithBodyHints(url, bodyText, method) {
  if (hasRequestBody(method)) return String(url || '');

  const hints = parseBodyHints(bodyText);
  if (!hints) return String(url || '');

  return withQueryParams(withPathParams(String(url || ''), hints.pathParams), hints.queryParams);
}

function selectRoute(service, route) {
  selected = {
    key: `${service.key}|${route.path}|${route.methods.join(',')}`,
    service,
    route,
  };
  setMethodOptions(route.methods.length ? route.methods : ['GET']);
  $('request-method').value = route.methods[0] || 'GET';
  const template = buildBodyTemplate(service, route);
  const pathResolvedUrl = withPathParams(routeUrl(service, route), template.pathParams);
  const resolvedUrl = withQueryParams(pathResolvedUrl, template.queryParams);
  $('request-url').value = resolvedUrl;
  $('request-open').href = resolvedUrl;
  $('request-content-type').value = route.body_params.length ? 'application/json' : 'text/plain';
  $('request-body').value = template.bodyText;
  renderBodyTemplate(template);
  $('selection-summary').textContent = `${service.label} ${route.methods.join(', ')} ${route.path}`;
  renderParamHints(route);
  renderCatalog();
}

async function copyTemplateToClipboard() {
  if (!selectedTemplateText) return;
  try {
    await navigator.clipboard.writeText(selectedTemplateText);
    $('template-meta').textContent = 'Template copied to clipboard.';
  } catch (_error) {
    $('template-meta').textContent = 'Copy failed. Clipboard access was denied.';
  }
}

function resetBodyToTemplate() {
  if (!selectedTemplateBody) {
    $('template-meta').textContent = 'This endpoint template uses URL query params; no request body to reset.';
    return;
  }
  $('request-body').value = selectedTemplateBody;
  $('template-meta').textContent = selectedTemplateBody
    ? 'Request body reset to template.'
    : 'No body template for this endpoint.';
}

async function refreshCatalog() {
  const response = await fetch(bootstrap.catalogUrl || '/api/endpoints/catalog', { cache: 'no-store' });
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  catalog = await response.json();
  templateCatalog = createTemplateCatalog(catalog);
  renderCatalog();
}

async function submitRequest() {
  const method = $('request-method').value;
  const bodyText = $('request-body').value;
  const hints = parseBodyHints(bodyText);
  const currentUrl = $('request-url').value.trim();

  let resolvedUrl = currentUrl;
  if (!hasRequestBody(method) && hints && selected?.service && selected?.route) {
    // Build from the canonical route template so path params can always be reapplied.
    const routeTemplateUrl = routeUrl(selected.service, selected.route);
    resolvedUrl = withQueryParams(withPathParams(routeTemplateUrl, hints.pathParams), hints.queryParams);
  } else {
    resolvedUrl = urlWithBodyHints(currentUrl, bodyText, method);
  }

  $('request-url').value = resolvedUrl;
  $('request-open').href = resolvedUrl || '#';

  const payload = {
    method,
    url: resolvedUrl,
    content_type: $('request-content-type').value.trim(),
    body: bodyText,
  };

  $('response-meta').textContent = 'Running...';
  $('response-body').textContent = '';

  try {
    const response = await fetch(bootstrap.requestUrl || '/api/endpoints/request', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    const result = await response.json();
    const contentType = result.content_type || result.headers?.['Content-Type'] || '';
    $('response-meta').textContent = `${result.status || response.status} ${result.reason || ''} ${contentType}`.trim();
    $('response-body').textContent = result.body_text || result.error || '';
  } catch (error) {
    $('response-meta').textContent = 'Request failed';
    $('response-body').textContent = String(error);
  }
}

function wireEvents() {
  $('route-search').addEventListener('input', renderCatalog);
  $('service-filter').addEventListener('change', renderCatalog);
  $('show-hidden').addEventListener('change', renderCatalog);
  $('show-assets').addEventListener('change', renderCatalog);
  $('show-unreachable').addEventListener('change', renderCatalog);
  $('refresh-catalog').addEventListener('click', async () => {
    $('catalog-meta').textContent = 'Refreshing...';
    try {
      await refreshCatalog();
    } catch (error) {
      $('catalog-meta').textContent = `Refresh failed: ${error}`;
    }
  });
  $('request-submit').addEventListener('click', submitRequest);
  $('template-copy').addEventListener('click', copyTemplateToClipboard);
  $('template-reset').addEventListener('click', resetBodyToTemplate);
  $('request-url').addEventListener('input', () => {
    $('request-open').href = $('request-url').value.trim() || '#';
  });
}

async function initChrome() {
  try {
    chromeApi = await import(SHELL_MODULE_URL);
    chromeApi.initTopbar({ currentService: 'korestack', urls: bootstrap.suiteUrls || {} });
    chromeApi.initAppBar({
      currentService: 'korestack',
      overline: 'Inspect And Probe',
      brandLabel: 'Endpoint Explorer',
      chips: bootstrap.chips || [],
    });
  } catch (_error) {
    console.warn('[KoreStack] Shared UI shell could not be loaded for endpoints page.');
  }
}

wireEvents();
renderCatalog();
if ((catalog.services || []).length) {
  const firstReachable = catalog.services.find((service) => service.reachable && service.manifest?.routes?.length);
  if (firstReachable) {
    selectRoute(firstReachable, firstReachable.manifest.routes[0]);
  }
}
void initChrome();
