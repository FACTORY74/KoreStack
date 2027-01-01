import { initAppBar, initDialogHost, initTopbar } from '/ui-elements/assets/js/chrome.js';
import { initPanels } from '/ui-elements/assets/js/panels.js';
import { createEditor } from './editor.js';
import { initFind, runFind, runFindNext, runFindPrevious, closeFindBar, applyFindQuery, getCurrentFindQuery } from './find.js';
import { initExplorer, refreshTree, renderTree, expandAncestors } from './explorer.js';
import { initChat } from './chat.js';
import { initExecutionConsole } from './execution-console.js';
import { initDebugger } from './debugger.js';
import { state } from './state.js';
import { initWorkItems } from './work-items.js';
import { initWorkbenchLayout } from './workbench-layout.js';
import { ACTION_ICONS } from '/ui-elements/assets/js/icons.js';

initTopbar({ currentService: 'korecode', urls: window.__koreSuiteUrls || {} });
initAppBar({
  currentService: 'korecode',
  overline: 'Code Editor',
  brandLabel: 'KoreCode',
  editorTabsSlot: 'kc-editor-tabs',
});
initDialogHost();
document.getElementById('btn-run-active').innerHTML = ACTION_ICONS.start(14);

const editorApi = createEditor({
  runFind,
  runFindNext,
  runFindPrevious,
  closeFindBar,
  applyFindQuery,
  getCurrentFindQuery,
  renderTree,
  expandAncestors,
  onTabChange: (path) => chat.onTabChange(path),
  onSelectionChange: (text) => chat.onSelectionChange(text),
});
const { editorView, openFile, getActiveTab, renderTabs, renderMeta, restoreTabs, revealLine, clearProgramCounter } = editorApi;

window.__kcApplyStructuredEdits = async (edits) => editorApi.applyStructuredEdits(edits);
window.__kcSaveTabs = async (paths) => editorApi.saveTabs(paths);
window.__kcReloadTabs = async (paths) => editorApi.reloadTabs(paths);

initExecutionConsole({
  getActiveTab,
  getCursorInfo: () => editorApi.getCursorInfo(),
  openFile,
  setActiveTab: editorApi.setActiveTab,
});
initDebugger({
  getActiveTab,
  getBreakpoints: () => editorApi.getBreakpoints(),
  revealLine,
  clearProgramCounter,
});

const workItems = initWorkItems();
const chat = initChat({
  getActiveTab,
  getContinueContext: () => editorApi.getContinueContext(),
  insertContinuation: (text) => editorApi.insertContinuation(text),
  insertFromChat: (text) => editorApi.insertTextAtSelection(text),
  getEditorSelection: () => editorApi.getEditorSelection(),
  getCursorInfo: () => editorApi.getCursorInfo(),
  getActiveWorkItemId: () => workItems.getActiveWorkItemId(),
  getWorkspaceRoot: () => state.root,
});

initFind({ editorView, getActiveTab });
initExplorer({
  openFile,
  beforeRootChanged: () => {
    // State changes persist immediately; keep this hook for the focused tab at the boundary.
    editorApi.renderTabs();
  },
  onRootChanged: async () => {
    editorApi.resetWorkspaceContext({ persist: false });
    await editorApi.restoreTabs();
    await chat.handleWorkspaceRootChanged();
    await workItems.refresh();
  },
  onWorkspaceRefresh: async () => {
    const activePath = getActiveTab()?.path;
    if (activePath) await editorApi.reloadTabs([activePath]);
  },
});
const workbenchLayout = initWorkbenchLayout({ onAssistantHidden: () => chat.setPanelVisible(false) });
document.getElementById('btn-ai').addEventListener('click', () => workbenchLayout.showAssistant());
const requestedPath = new URLSearchParams(window.location.search).get('path');
initPanels({
  panelsEl: document.getElementById('code-app'),
  leftEl: document.getElementById('code-sidebar'),
  splitterEl: document.getElementById('code-splitter'),
  minLeft: 160,
  maxLeft: 600,
  storageKey: 'korecode-sidebar-w',
});

void boot();

async function boot() {
  await refreshTree();
  try {
    await workItems.refresh();
  } catch (error) {
    console.error('Unable to load work items:', error);
  }
  await restoreTabs();
  if (requestedPath) {
    try {
      await openFile(requestedPath);
      window.history.replaceState({}, '', window.location.pathname);
    } catch (error) {
      console.error(`Unable to open requested file '${requestedPath}':`, error);
    }
  }
  await chat.handleWorkspaceRootChanged();
  renderTabs();
  renderMeta();
}
