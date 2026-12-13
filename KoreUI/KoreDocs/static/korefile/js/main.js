/**
 * main.js — KoreFile explorer entry point.
 *
 * Wires together: appMenu, tabs, tree panel, file list, toolbar, breadcrumb,
 * search box, and import button.
 */

import { initAppMenuEvents, initKoreDocsShell, renderAppMenu } from '/ui-elements/assets/js/chrome.js';
import * as tree     from './tree.js?v=20261213b';
import * as filelist from './filelist.js?v=20261213c';
import * as api      from './api.js';
import * as dialogs  from './dialogs.js';
import { svgIconMask } from '/ui-elements/assets/js/svgicons.js';

const DOWNLOAD_SVG = svgIconMask('download-svgrepo-com', { size: 14 });

// ── App menu ────────────────────────────────────────────────────

renderAppMenu({
  app: 'korefile',
  appLabel: 'KoreFile',
  titleId: 'kf-title',
  dirtyId: 'kf-dirty',
  initialTitle: 'File Explorer',
  menus: [
    {
      id: 'file',
      label: 'File',
      items: [
        { action: 'new-file',   label: 'New File…' },
        { action: 'new-folder', label: 'New Folder…' },
        { separator: true },
        { action: 'import-fs',  label: 'Import from File Storage' },
      ],
    },
  ],
});

initAppMenuEvents(action => {
  if (action === 'new-file')   _newFile();
  if (action === 'new-folder') document.getElementById('btn-new-folder').click();
  if (action === 'import-fs')  _importFs();
});

// ── Tab bar ─────────────────────────────────────────────────────

initKoreDocsShell({
  app:        'korefile',
  overline: 'File Manager',
  brandLabel: 'KoreFile',
  brandIcon: 'korefile',
  urls:       window.__koreSuiteUrls || {},
});

// ── State ───────────────────────────────────────────────────────

let _currentFolder = null;   // folder object { id, path, name, … }
let _allFilesView = false;

// ── Initial load ────────────────────────────────────────────────

(async () => {
  const folders = await tree.refresh();
  let target = null;
  try {
    const saved = JSON.parse(localStorage.getItem('koredocs:kf:scroll') || 'null');
    if (saved && saved.folderId) {
      target = folders.find(f => f.id === saved.folderId) || null;
    }
  } catch { /* ignore */ }
  if (!target) target = folders.find(f => f.path === '/') || folders[0];
  if (target) _selectFolder(target);
})();

// ── Tree selection ───────────────────────────────────────────────

document.addEventListener('kf:select', e => {
  _selectFolder(e.detail.folder);
});

document.addEventListener('kf:refresh', async () => {
  await tree.refresh();
  if (_currentFolder) {
    const updated = tree.getFolders().find(f => f.id === _currentFolder.id);
    if (updated) _selectFolder(updated);
  }
});

function _selectFolder(folder) {
  clearTimeout(_searchTimer);
  _allFilesView = false;
  document.getElementById('btn-all-files').setAttribute('aria-pressed', 'false');
  _currentFolder = folder;
  tree.select(folder.id);
  _renderBreadcrumb(folder);
  filelist.loadFolder(folder.id);
}

function _showAllFiles() {
  clearTimeout(_searchTimer);
  _allFilesView = true;
  _currentFolder = null;
  tree.select(null);
  document.getElementById('btn-all-files').setAttribute('aria-pressed', 'true');
  _searchInput.value = '';
  document.getElementById('btn-clear-search').hidden = true;
  document.getElementById('kf-breadcrumb').innerHTML = '<span class="bc-seg" aria-current="page">All Datauser Files</span>';
  filelist.loadAllFiles();
}

function _loadCurrentView() {
  if (_allFilesView) return filelist.loadAllFiles();
  if (_currentFolder) return filelist.loadFolder(_currentFolder.id);
}

// ── Breadcrumb ───────────────────────────────────────────────────

function _renderBreadcrumb(folder) {
  const bc = document.getElementById('kf-breadcrumb');
  const folders = tree.getFolders();
  const segments = _pathSegments(folder, folders);
  bc.innerHTML = segments.map((seg, i) => {
    const isLast = i === segments.length - 1;
    return isLast
      ? `<span class="bc-seg">${_esc(seg.label)}</span>`
      : `<span class="bc-seg" data-id="${seg.id}">${_esc(seg.label)}</span>
         <span class="bc-sep">/</span>`;
  }).join('');

  bc.querySelectorAll('.bc-seg[data-id]').forEach(el => {
    el.addEventListener('click', () => {
      const f = folders.find(x => x.id === parseInt(el.dataset.id, 10));
      if (f) _selectFolder(f);
    });
  });
}

function _pathSegments(folder, folders) {
  const byId = {};
  for (const f of folders) byId[f.id] = f;
  const segs = [];
  let cur = folder;
  while (cur) {
    segs.unshift({ id: cur.id, label: cur.path === '/' ? 'Root' : cur.name });
    cur = cur.parent_id != null ? byId[cur.parent_id] : null;
  }
  return segs;
}

// ── Toolbar ──────────────────────────────────────────────────────

document.getElementById('btn-new-file').addEventListener('click', _newFile);
document.getElementById('btn-import-fs').addEventListener('click', _importFs);
document.getElementById('btn-all-files').addEventListener('click', _showAllFiles);

async function _newFile() {
  const folderId = _currentFolder?.id ?? 1;
  await filelist.createNewFile(folderId);
}

async function _importFs() {
  const btn = document.getElementById('btn-import-fs');
  btn.disabled = true;
  btn.textContent = 'Importing…';
  try {
    const result = await api.importFs();
    await dialogs.alert(
      'Import Complete',
      `Imported: ${result.imported}  Skipped: ${result.skipped}  Errors: ${result.errors}`,
    );
    await _loadCurrentView();
    await tree.refresh();
  } catch (err) {
    await dialogs.alert('Import Failed', err.message || 'Import failed.');
  } finally {
    btn.disabled = false;
    btn.innerHTML = `${DOWNLOAD_SVG} Import FS Files`;
  }
}

// ── Search ───────────────────────────────────────────────────────

let _searchTimer = null;
const _searchInput = document.getElementById('kf-search');

_searchInput.addEventListener('input', () => {
  clearTimeout(_searchTimer);
  const q = _searchInput.value.trim();
  document.getElementById('btn-clear-search').hidden = !q;
  if (!q) {
    _loadCurrentView();
    return;
  }
  _searchTimer = setTimeout(() => filelist.loadSearch(q), 280);
});

_searchInput.addEventListener('keydown', e => {
  if (e.key === 'Escape') {
    _searchInput.value = '';
    document.getElementById('btn-clear-search').hidden = true;
    _loadCurrentView();
  }
});

document.getElementById('btn-clear-search').addEventListener('click', () => {
  _searchInput.value = '';
  document.getElementById('btn-clear-search').hidden = true;
  _loadCurrentView();
  _searchInput.focus();
});

// ── Resize handle ─────────────────────────────────────────────────

const _handle = document.getElementById('kf-resize-handle');
const _panel  = document.getElementById('kf-tree-panel');
let   _drag   = null;

_handle.addEventListener('mousedown', e => {
  _drag = { startX: e.clientX, startW: _panel.offsetWidth };
  _handle.classList.add('dragging');
  e.preventDefault();
});
document.addEventListener('mousemove', e => {
  if (!_drag) return;
  const w = Math.max(140, Math.min(420, _drag.startW + e.clientX - _drag.startX));
  _panel.style.width = w + 'px';
  document.documentElement.style.setProperty('--kf-tree-w', w + 'px');
});
document.addEventListener('mouseup', () => {
  if (_drag) { _drag = null; _handle.classList.remove('dragging'); }
});

// ── Helpers ──────────────────────────────────────────────────────

function _esc(s) {
  return String(s)
    .replace(/&/g,'&amp;').replace(/</g,'&lt;')
    .replace(/>/g,'&gt;').replace(/"/g,'&quot;');
}
