import { initAppBar, initTopbar } from "/ui-elements/assets/js/chrome.js";
import { initWorkspaceLayouts, resetWorkspaceLayout } from "/ui-elements/assets/js/workspace.js";

// ============================================================
// MiniAgentFramework Web UI - app.js
// Vanilla JS - no build step, no dependencies.
// ============================================================

// ====================================================================================================
// MARK: CONFIG
// ====================================================================================================
const API_BASE          = "";           // same origin
const SERVICE = document.documentElement.dataset.agentService;
const AGENT2 = SERVICE === "koreagent2";
const AGENT_VERSION = AGENT2 ? 2 : 1;
const STORAGE_PREFIX = AGENT2 ? "koreagent2" : "maf";
const SESSION_STORAGE_KEY   = `${STORAGE_PREFIX}.activeSession`;
const INPUT_DRAFT_KEY       = `${STORAGE_PREFIX}.inputDraft`;
const WRAP_STATE_KEY        = `${STORAGE_PREFIX}.wrapState`;
const HISTORY_PREFIX        = `${STORAGE_PREFIX}_history_`;
let   _sessionId        = _restoreSessionId();  // mutable: /chat resume changes this
const POLL_LLM_MS       = 10_000;
const POLL_QUEUE_MS     = 3_000;
const POLL_TIMELINE_MS  = 30_000;
const POLL_LATEST_LOG_MS = 15_000;   // fallback only - /logs/stream SSE handles normal case
const MAX_QUEUE_ITEMS   = 10;
const MAX_LOG_LINES_LIVE = 500;
const MAX_CHAT_MESSAGES = 200;

// CSS class name constants used by panel and tag state toggles.
const CSS_NOWRAP       = "kcui-panel-body--nowrap";
const CSS_LIVE_FOLLOW  = "kcui-panel-body--live-follow";
const CSS_WRAP_ACTIVE  = "is-on";

// All registered slash commands - used for command-name tab completion.
const V1_COMMANDS = ["/shadow", "/reskill", "/tools", "/comms"];
const _ALL_COMMANDS = [
    "/help", "/rounds", "/stoprun", "/shadow",
    "/clearmemory", "/reskill", "/sandbox", "/tools",
    "/deletelogs",
    "/workflow", "/workflows",
    "/version", "/chat", "/kccompress", "/workspace",
    "/comms",
].filter(cmd => !AGENT2 || !V1_COMMANDS.includes(cmd));

// Sub-commands for /chat.
const _CHAT_SUBS = ["new", "name", "list", "resume", "resumecopy", "park", "delete", "info"];

// Sub-commands for /tools.
const _TOOLS_SUBS = ["active", "all"];

// Sub-commands for /workflow.
const _WORKFLOW_SUBS = ["export", "import", "inspect"];

// Sub-commands and options for /comms.
const _COMMS_SUBS          = ["delivery"];
const _COMMS_DELIVERY_SUBS = ["bind"];
const _COMMS_BIND_OPTIONS  = ["--connection", "--to", "--to-list", "--subject", "--chat"];
const _WORKSPACE_SUBS      = ["clear"];

// Keep completions and their hints together. Only the option key is inserted.
const _SHADOW_HINTS = {
    on:     "Compare routing in this chat without changing execution.",
    off:    "Stop comparisons and clear this chat’s counters.",
    status: "Show counters, category scores and mapped tools.",
};

// Pre-compiled log line classification patterns.
const RE_LOG_TOOL_ROUND = /^TOOL ROUND\s+\d+/i;
const RE_LOG_ERROR      = /error|exception|failed/i;
const RE_LOG_OK         = /completed|success/i;

// ====================================================================================================
// MARK: STATE
// ====================================================================================================
let _logLines       = [];
let _logEventSource = null;
let _inputHistory   = [];     // loaded per conversation from server on init or session switch
let _historyIdx        = -1;     // -1 = not browsing history
let _historyDraft      = null;   // unsent text preserved while browsing input history
let _llmReachable      = true;
let _queueResizeObserver  = null;
let _currentLogPath       = "";
let _logScrollCtl      = null;
let _chatScrollCtl     = null;
let _historyRevision = 0;
let _replyTimer = null;
const _liveRuns = new Set();
let _logLineLimit      = MAX_LOG_LINES_LIVE;
let _sessionTitle      = "";

// Tab-completion state.
let _completions  = { sessions: [], workflow_names: [] };
let _suggestItems = [];   // current filtered candidate list
let _suggestIdx   = -1;   // highlighted row index (-1 = none)
let _suggestBase  = "";   // portion of input before the completion token

// ====================================================================================================
// MARK: DOM REFS
// ====================================================================================================
const $ = id => document.getElementById(id);

const dom = {
    llmHost:      () => $("llm-host"),
    llmModel:     () => $("llm-model"),
    llmCtx:       () => $("llm-ctx"),
    log:          () => $("log-body"),
    chat:         () => $("chat-body"),
    chatTitle:    () => $("chat-panel-title"),
    input:        () => $("chat-input"),
    sendBtn:      () => $("send-btn"),
};

function _restoreSessionId() {
    try {
        const raw = sessionStorage.getItem(SESSION_STORAGE_KEY);
        if (raw) {
            const saved = JSON.parse(raw);
            if (saved && typeof saved.sessionId === "string" && saved.sessionId.trim()) {
                return saved.sessionId.trim();
            }
        }
    } catch (_) { /* ignore */ }
    return "web_" + Date.now();
}

function _persistActiveSession() {
    try {
        sessionStorage.setItem(SESSION_STORAGE_KEY, JSON.stringify({
            sessionId: _sessionId,
            title: _sessionTitle,
        }));
    } catch (_) { /* ignore */ }
}

function _saveInputDraft(text) {
    try { sessionStorage.setItem(INPUT_DRAFT_KEY, text); } catch (_) { /* ignore */ }
}

function _restoreInputDraft() {
    try { return sessionStorage.getItem(INPUT_DRAFT_KEY) || ""; } catch (_) { return ""; }
}

function _clearInputDraft() {
    try { sessionStorage.removeItem(INPUT_DRAFT_KEY); } catch (_) { /* ignore */ }
}

function _restoreSessionUiState() {
    try {
        const raw = sessionStorage.getItem(SESSION_STORAGE_KEY);
        if (!raw) return;
        const saved = JSON.parse(raw);
        if (saved && typeof saved.title === "string") {
            _setChatPanelTitle(saved.title, { persist: false });
        }
    } catch (_) { /* ignore */ }
}

function _setChatPanelTitle(title, { persist = true } = {}) {
    _sessionTitle = String(title || "").trim();
    dom.chatTitle().textContent = _sessionTitle;
    if (persist) _persistActiveSession();
}

function _resolveSessionTitle(sessionId, title) {
    const resolved = String(title || "").trim();
    if (resolved) return resolved;
    return String(sessionId || "").trim();
}

function _consumeRequestedSession() {
    try {
        const url = new URL(window.location.href);
        const sessionId = (url.searchParams.get("session_id") || "").trim();
        const name = (url.searchParams.get("name") || "").trim();
        if (!sessionId) return null;
        url.searchParams.delete("session_id");
        url.searchParams.delete("name");
        window.history.replaceState({}, "", url.toString());
        return { sessionId, name };
    } catch (_) {
        return null;
    }
}

// ====================================================================================================
// MARK: PANEL AUTO-FOLLOW
// ====================================================================================================

function _createPanelScrollController(panel, {
    threshold = 4,
    initialLive = true,
    allowAutoResume = true,
    onLiveChange = null,
} = {}) {
    const state = {
        panel,
        threshold,
        live: initialLive,
        rafId: null,
        suppressScrollEvent: false,
        resizeObserver: null,
    };

    function _notify() {
        if (typeof onLiveChange === "function") onLiveChange(state.live);
    }

    function isNearBottom() {
        return (panel.scrollHeight - panel.scrollTop - panel.clientHeight) <= state.threshold;
    }

    function _flushFollow() {
        state.rafId = null;
        if (!state.live) return;
        state.suppressScrollEvent = true;
        panel.scrollTop = Math.max(0, panel.scrollHeight - panel.clientHeight);
        requestAnimationFrame(() => {
            state.suppressScrollEvent = false;
        });
    }

    function followNow() {
        if (!state.live) return;
        if (state.rafId !== null) {
            cancelAnimationFrame(state.rafId);
            state.rafId = null;
        }
        _flushFollow();
    }

    function followSoon() {
        if (!state.live) return;
        if (state.rafId !== null) return;
        state.rafId = requestAnimationFrame(_flushFollow);
    }

    function setLive(nextLive, { snap = false } = {}) {
        const normalized = !!nextLive;
        if (state.live === normalized) {
            if (normalized && snap) followNow();
            return;
        }
        state.live = normalized;
        _notify();
        if (state.live && snap) followNow();
    }

    function runWithoutScrollTracking(callback) {
        state.suppressScrollEvent = true;
        try {
            callback();
        } finally {
            requestAnimationFrame(() => {
                state.suppressScrollEvent = false;
            });
        }
    }

    panel.addEventListener("scroll", () => {
        if (state.suppressScrollEvent) return;
        if (isNearBottom()) {
            if (allowAutoResume) setLive(true);
        }
    });

    panel.addEventListener("wheel", (e) => {
        if (e.deltaY < 0) setLive(false);
        if (allowAutoResume && e.deltaY > 0 && isNearBottom()) setLive(true);
    }, { passive: true });

    panel.addEventListener("pointerdown", (e) => {
        const rect = panel.getBoundingClientRect();
        if (e.clientX >= rect.left + panel.clientWidth) {
            setLive(false);
        }
    });

    if (window.ResizeObserver) {
        state.resizeObserver = new ResizeObserver(() => {
            if (state.live) followNow();
        });
        state.resizeObserver.observe(panel);
    }

    _notify();
    if (state.live) followSoon();
    return {
        get live() { return state.live; },
        setLive,
        followSoon,
        followNow,
        isNearBottom,
        runWithoutScrollTracking,
    };
}

// ====================================================================================================
// MARK: FETCH HELPERS
// ====================================================================================================

async function apiFetch(path, opts) {
    try {
        const res = await fetch(API_BASE + path, opts);
        if (!res.ok) {
            const txt = await res.text().catch(() => "");
            console.warn("API error", path, res.status, txt);
            return null;
        }
        return await res.json();
    } catch (e) {
        console.warn("fetch failed", path, e.message);
        return null;
    }
}

// ====================================================================================================
// MARK: LLM STATUS
// ====================================================================================================

async function refreshLlmStatus() {
    const data = await apiFetch("/api/status/llm");
    _llmReachable = Boolean(data?.llm_running);
    dom.llmHost().textContent = _llmReachable ? `${data.host} (${data.backend})` : "unreachable";
    dom.llmModel().textContent = data?.model || "";
    dom.llmCtx().textContent = data?.num_ctx ? data.num_ctx.toLocaleString() + " ctx" : "";
}

// ====================================================================================================
// MARK: QUEUE STATUS
// ====================================================================================================

async function refreshQueue() {
    const data = await apiFetch("/queue");
    if (!data) return;
    if (data.pending_switch) {
        _applySessionSwitch(data.pending_switch.session_id, data.pending_switch.name || "");
    }
}

function _applySessionSwitch(sessionId, name) {
    _liveRuns.clear();
    _sessionId = sessionId;
    const label = _resolveSessionTitle(sessionId, name);
    _setChatPanelTitle(label);
    clearChatPanel();
    if (label) {
        appendChatMessage("agent", "\u2500\u2500\u2500 Session: " + label + " \u2500\u2500\u2500");
    }
    const historyLoad = _loadSessionHistory(sessionId);
    _loadHistory();
    _loadCompletions();
    return historyLoad;
}

function resetLayout() {
    resetWorkspaceLayout($("main-grid").dataset.kcuiLayoutKey);
}

function initSplitters() {
    initWorkspaceLayouts();
}


// ====================================================================================================
// MARK: WRAP TOGGLE
// ====================================================================================================

function toggleWrap(bodyId, btnId) {
    const body = $(bodyId);
    const btn  = $(btnId);
    if (!body || !btn) return;
    const ctl = body === dom.log() ? _logScrollCtl : (body === dom.chat() ? _chatScrollCtl : null);
    const wasLive = ctl ? ctl.live : null;

    const applyToggle = () => {
        // Capture anchor before reflow: first child whose bottom edge meets the panel midpoint.
        const bodyRect = body.getBoundingClientRect();
        const midY     = bodyRect.top + bodyRect.height / 2;
        let anchor     = null;
        for (const child of body.children) {
            if (child.getBoundingClientRect().bottom >= midY) { anchor = child; break; }
        }
        const anchorTopBefore = anchor ? anchor.getBoundingClientRect().top : null;

        // Toggle class - triggers browser reflow.
        const nowrapOn = body.classList.toggle(CSS_NOWRAP);
        btn.classList.toggle(CSS_WRAP_ACTIVE, !nowrapOn);

        // After reflow the anchor may have moved in viewport coords (content height changed).
        // Compensate by exactly that delta so the anchor stays at the same screen position.
        if (anchor !== null && anchorTopBefore !== null) {
            const delta = anchor.getBoundingClientRect().top - anchorTopBefore;
            if (delta !== 0) {
                body.scrollTop += delta;
            }
        }
    };

    if (ctl) {
        ctl.runWithoutScrollTracking(applyToggle);
        if (wasLive) ctl.followSoon();
        _saveWrapState();
        return;
    }

    applyToggle();
    _saveWrapState();
}

function _saveWrapState() {
    try {
        localStorage.setItem(WRAP_STATE_KEY, JSON.stringify({
            log:  !$('log-body')?.classList.contains(CSS_NOWRAP),
            chat: !$('chat-body')?.classList.contains(CSS_NOWRAP),
        }));
    } catch (_) { /* ignore */ }
}

function _restoreWrapState() {
    try {
        const raw = localStorage.getItem(WRAP_STATE_KEY);
        if (!raw) return;
        const saved = JSON.parse(raw);
        if (saved.log)  { $('log-body')?.classList.remove(CSS_NOWRAP);  $('wrap-btn-log')?.classList.add(CSS_WRAP_ACTIVE); }
        if (saved.chat) { $('chat-body')?.classList.remove(CSS_NOWRAP); $('wrap-btn-chat')?.classList.add(CSS_WRAP_ACTIVE); }
    } catch (_) { /* ignore */ }
}

// ====================================================================================================
// MARK: LOG STREAM (SSE)
// ====================================================================================================

let _prevLogWasSep = false;

function _logLineClass(text) {
    if (!text) return "";
    const t = text.trim();
    if (t.startsWith("=") && t.endsWith("=")) return "log-sep";
    if (_prevLogWasSep) {
        if (RE_LOG_TOOL_ROUND.test(t)) return "log-tool-round";
        return "log-title";
    }
    if (t.startsWith("[progress]"))            return "log-progress";
    if (t.startsWith("[thinking]") || t.startsWith("[/thinking]")) return "log-thinking";
    if (t.includes("[SCHEDULER]"))             return "sched";
    if (RE_LOG_ERROR.test(t))                  return "error";
    if (RE_LOG_OK.test(t))                     return "success";
    return "";
}

function _logRow(text) {
    const div   = document.createElement("div");
    const t     = text ? text.trim() : "";
    div.className = "log-line " + _logLineClass(text);
    _prevLogWasSep = (t.startsWith("=") && t.endsWith("="));
    div.textContent = text;
    return div;
}

function appendLogLine(text) {
    const div = _logRow(text);
    dom.log().appendChild(div);
    _logLines.push(div);
    // Trim excess only for aggregate live-stream mode; specific file views keep the full file.
    while (_logLineLimit > 0 && _logLines.length > _logLineLimit) {
        const old = _logLines.shift();
        old.remove();
    }
    if (_logScrollCtl) _logScrollCtl.followSoon();
}

function _showLogHistory(lines) {
    const panel = dom.log();
    const rows  = document.createDocumentFragment();
    _prevLogWasSep = false;
    _logLines = [];
    for (const text of lines) {
        const row = _logRow(text);
        rows.appendChild(row);
        _logLines.push(row);
    }
    // One paint, already at the tail, even for a manually selected (paused) file.
    panel.replaceChildren(rows);
    panel.scrollTo({ top: panel.scrollHeight, behavior: "instant" });
    panel.removeAttribute("aria-busy");
}

function _displayLogPath(path) {
    if (!path) return "";
    const normalized = path.replace(/\\/g, "/");
    return normalized.split("/").pop();
}

function _setLogPanelTitle(path) {
    const titleEl = $("log-panel-title");
    if (!titleEl) return;
    const displayPath = _displayLogPath(path);
    titleEl.textContent = displayPath ? "Log: " + displayPath : "Log";
}


function startLogStream() {
    _openLogStream("");
}

function _switchLogStream(path) {
    if (path && path !== _currentLogPath) _openLogStream(path);
}

function _openLogStream(path) {
    _logEventSource?.close();
    _logEventSource = null;
    _currentLogPath = path;
    _logLineLimit   = path ? 0 : MAX_LOG_LINES_LIVE;
    _setLogPanelTitle(path);

    const panel = dom.log();
    panel.setAttribute("aria-busy", "true");
    panel.textContent = "Loading...";
    _logLines = [];

    // Let the loading state paint before parsing and laying out a large snapshot.
    requestAnimationFrame(() => {
        if (_currentLogPath === path && !_logEventSource) _connectLogStream(path, panel);
    });
}

function _connectLogStream(path, panel) {
    const url = path ? "/logs/file?snapshot=true&path=" + encodeURIComponent(path)
                     : "/logs/stream?snapshot=true";
    const source = new EventSource(API_BASE + url);
    _logEventSource = source;
    source.onmessage = e => {
        if (source !== _logEventSource) return;
        const data = JSON.parse(e.data);
        if (!path && data.path && _logScrollCtl?.live) {
            _switchLogStream(data.path);
            return;
        }
        if (data.type === "history") {
            _showLogHistory(data.lines);
        } else if (data.text !== undefined) {
            appendLogLine(data.text);
        }
    };
    source.onerror = () => {
        if (source !== _logEventSource) return;
        // EventSource retries transient failures and sends a fresh snapshot.
        if (source.readyState === EventSource.CLOSED) {
            _currentLogPath = "";
            panel.removeAttribute("aria-busy");
            if (!_logLines.length) panel.textContent = "Unable to load log.";
        } else if (panel.hasAttribute("aria-busy")) {
            panel.textContent = "Reconnecting...";
        }
    };
}

async function refreshLatestLogFile() {
    if (!_logScrollCtl || !_logScrollCtl.live) return;
    const source = _logEventSource;
    const data   = await apiFetch("/logs/latest");
    if (!data?.path || source !== _logEventSource || !_logScrollCtl.live) return;
    if (data.path === _currentLogPath) return;
    _switchLogStream(data.path);
}

// ----------------------------------------------------------------------------------------------------

function _setLiveBtn(on) {
    const btn = $("log-btn-live");
    const body = dom.log();
    if (!btn) return;
    btn.classList.toggle(CSS_WRAP_ACTIVE, on);
    if (body) body.classList.toggle(CSS_LIVE_FOLLOW, on);
}

function toggleLogLive() {
    if (!_logScrollCtl) return;
    const nextLive = !_logScrollCtl.live;
    _logScrollCtl.setLive(nextLive, { snap: nextLive });
    if (nextLive) refreshLatestLogFile();
}

// ----------------------------------------------------------------------------------------------------

function _updateSandboxBtn(sandboxOn) {
    const btn = $('sandbox-btn');
    if (!btn) return;
    if (sandboxOn) {
        btn.textContent = "sandbox on";
        btn.classList.remove("sandbox-off");
        btn.classList.add("sandbox-on");
    } else {
        btn.textContent = "sandbox off";
        btn.classList.remove("sandbox-on");
        btn.classList.add("sandbox-off");
    }
}

async function toggleSandbox() {
    const current = await apiFetch("/settings/sandbox");
    if (!current) return;
    const next = !current.sandbox;
    const result = await apiFetch("/settings/sandbox?enabled=" + next, { method: "POST" });
    if (result) _updateSandboxBtn(result.sandbox);
}

async function _initSandboxBtn() {
    const data = await apiFetch("/settings/sandbox");
    if (data) _updateSandboxBtn(data.sandbox);
}

// ----------------------------------------------------------------------------------------------------

function _updateWebSkillsBtn(webOn) {
    const btn = $('webskills-btn');
    if (!btn) return;
    if (webOn) {
        btn.textContent = "web on";
        btn.classList.remove("webskills-off");
        btn.classList.add("webskills-on");
    } else {
        btn.textContent = "web off";
        btn.classList.remove("webskills-on");
        btn.classList.add("webskills-off");
    }
}

async function toggleWebSkills() {
    const current = await apiFetch("/settings/webskills");
    if (!current) return;
    const next = !current.webskills;
    const result = await apiFetch("/settings/webskills?enabled=" + next, { method: "POST" });
    if (result) _updateWebSkillsBtn(result.webskills);
}

async function _initWebSkillsBtn() {
    const data = await apiFetch("/settings/webskills");
    if (data) _updateWebSkillsBtn(data.webskills);
}

// ----------------------------------------------------------------------------------------------------

async function logNavStep(delta) {
    // delta: -1 = older (up), +1 = newer (down).
    const data = await apiFetch("/logs");
    if (!data || !data.log_dirs) return;

    // Flatten all files into a single chronological list (oldest first).
    const allFiles = [];
    const dirs = data.log_dirs.slice().reverse();   // /logs returns newest-first; reverse to oldest-first
    for (const d of dirs) {
        const files = d.files.slice().reverse();    // files also newest-first within a dir
        for (const f of files) {
            allFiles.push(d.date + "/" + f);
        }
    }

    // Find current position by matching the tail of _currentLogPath.
    const curTail = _currentLogPath.replace(/\\/g, "/").split("/logs/").pop() || "";
    let idx = allFiles.findIndex(p => p === curTail);
    if (idx < 0) idx = allFiles.length - 1;  // default to newest if unknown

    const next = allFiles[idx + delta];
    if (!next) return;  // already at boundary

    // Navigating away from live stream pauses follow mode.
    if (_logScrollCtl && _logScrollCtl.live) {
        _logScrollCtl.setLive(false);
    }

    const logsDir = _currentLogPath.replace(/\\/g, "/").split("/logs/")[0] + "/logs/";
    _switchLogStream(logsDir + next);
}

// ====================================================================================================
// MARK: CHAT
// ====================================================================================================

async function makePersistent() {
    const { kcuiAlert } = await import("/ui-elements/assets/js/dialogs.js");
    const prompts = Array.from(dom.chat().querySelectorAll(".chat-msg.user .msg-text"), el => el.textContent.trim());
    prompts.push(dom.input().value.trim());
    const turns = prompts.filter(text => text && !text.startsWith("/"));
    if (!turns.length) return kcuiAlert("Make persistent", "Type an objective or choose a conversation first.");
    try {
        // Keep the draft in this tab, never in the URL or a server-side task until reviewed.
        sessionStorage.setItem("koreagent.taskDraft", JSON.stringify(turns.slice(-5)));
    } catch {
        return kcuiAlert("Draft unavailable", "Allow session storage to preview the brief, or create it from Persistent tasks.");
    }
    window.location.assign("/tasks#delegate");
}

function responseMetrics(metrics) {
    if (!metrics) return "Metrics unavailable";
    const parts = [];
    const input = metrics.context_tokens ?? metrics.tokens;
    const speed = Number(metrics.tokens_per_second ?? metrics.tps);
    if (Number.isFinite(input)) parts.push(input.toLocaleString("en-US") + " in");
    if (Number.isFinite(metrics.completion_tokens)) {
        parts.push(metrics.completion_tokens.toLocaleString("en-US") + " out");
    }
    if (Number.isFinite(speed) && speed > 0) parts.push(speed.toFixed(1) + " tok/s");
    if (Number.isFinite(metrics.elapsed_ms)) parts.push((metrics.elapsed_ms / 1000).toFixed(1) + "s");
    return parts.join(" | ") || "Metrics unavailable";
}

const replyTags = new Set("p br strong em ol ul li blockquote pre code hr h1 h2 h3 h4 h5 h6 table thead tbody tr th td a".split(" "));

function renderReply(body, markup) {
    // Responses can also come from local storage. Copy only formatting, never raw elements or attributes.
    const template = document.createElement("template");
    template.innerHTML = markup;
    function copy(source, target) {
        for (const node of source.childNodes) {
            if (node.nodeType === Node.TEXT_NODE) {
                target.append(node.data);
                continue;
            }
            const tag = node.localName;
            if (tag === "img") {
                target.append(node.getAttribute("alt") || "");
                continue;
            }
            if (!replyTags.has(tag)) continue;
            const el = document.createElement(tag);
            if (tag === "a" && /^https?:\/\//i.test(node.getAttribute("href"))) {
                el.href = node.getAttribute("href");
                el.target = "_blank";
                el.rel = "noopener noreferrer";
            }
            if (tag === "ol" && /^\d+$/.test(node.getAttribute("start"))) el.start = node.start;
            copy(node, el);
            if (tag === "table") {
                const container = document.createElement("div");
                container.className = "kcui-table-wrap";
                el.className = "kcui-table kcui-table--dense";
                container.append(el);
                target.append(container);
            } else {
                target.append(el);
            }
        }
    }
    body.classList.add("reply-markdown");
    copy(template.content, body);
}

function appendChatMessage(role, text, meta, markup) {
    const el    = dom.chat();
    const wrap  = document.createElement("div");
    wrap.className = "chat-msg " + role;

    const label = document.createElement("div");
    label.className = "msg-role";
    label.textContent = role === "user" ? "You" : "Agent";

    const body  = document.createElement("div");
    body.className = "msg-text";
    if (role === "agent" && markup) renderReply(body, markup);
    else body.textContent = text;

    wrap.appendChild(label);
    wrap.appendChild(body);

    if (meta) {
        const m = document.createElement("div");
        m.className = "msg-meta";
        m.textContent = meta;
        wrap.appendChild(m);
    }

    el.appendChild(wrap);
    if (_chatScrollCtl) _chatScrollCtl.followSoon();
    return wrap;
}

function clearChatPanel() {
    dom.chat().replaceChildren();
    if (_chatScrollCtl) _chatScrollCtl.followNow();
}

function appendChatLine(wrap, text) {
    if (!wrap) return;
    const body = wrap.querySelector(".msg-text");
    if (!body) return;
    body.textContent = body.textContent ? body.textContent + "\n" + text : text;
    if (_chatScrollCtl) _chatScrollCtl.followSoon();
}

function appendThinking(runId, text = "thinking...") {
    const el   = dom.chat();
    const existing = el.querySelector(".chat-thinking[data-run-id='" + runId + "']");
    if (existing) {
        if (existing.textContent !== text) existing.textContent = text;
        return;
    }
    const wrap = document.createElement("div");
    wrap.className = "chat-thinking";
    wrap.setAttribute("data-run-id", runId);
    wrap.setAttribute("role", "status");
    wrap.textContent = text;
    el.appendChild(wrap);
    if (_chatScrollCtl) _chatScrollCtl.followSoon();
}

function removeThinking(runId) {
    const el = dom.chat().querySelector(".chat-thinking[data-run-id='" + runId + "']");
    if (el) el.remove();
}

// ====================================================================================================
// MARK: RUN STREAM (SSE per prompt)
// ====================================================================================================

function listenRun(runId, sessionId) {
    // Each run gets its own EventSource so concurrent in-flight requests
    // do not cancel each other.
    const es = new EventSource(API_BASE + "/runs/" + encodeURIComponent(runId) + "/stream?render=true");
    let progressWrap = null;
    _liveRuns.add(runId);

    function closeRun() {
        _liveRuns.delete(runId);
        removeThinking(runId);
        es.close();
    }

    es.onmessage = e => {
        if (sessionId !== _sessionId) {
            closeRun();
            return;
        }
        try {
            const ev = JSON.parse(e.data);
            if (ev.type === "start") {
                appendChatMessage("user", ev.prompt);
                if (ev.prompt && ev.prompt.startsWith("/")) {
                    startLogStream();
                }
                appendThinking(runId);
            } else if (ev.type === "log_file") {
                // Only follow the new log file if live mode is active.
                if (_logScrollCtl && _logScrollCtl.live) {
                    _switchLogStream(ev.path);
                }
            } else if (ev.type === "progress") {
                if (!progressWrap) {
                    progressWrap = appendChatMessage("agent", ev.text);
                } else {
                    appendChatLine(progressWrap, ev.text);
                }
            } else if (ev.type === "response") {
                removeThinking(runId);
                const meta = responseMetrics(ev);
                const sessionSwitch = ev.session_switch;
                if (sessionSwitch && typeof sessionSwitch.session_id === "string" && sessionSwitch.session_id.trim()) {
                    _applySessionSwitch(sessionSwitch.session_id, sessionSwitch.name || "").then(() => {
                        appendChatMessage("agent", ev.response, meta, ev.markup);
                    });
                } else {
                    appendChatMessage("agent", ev.response, meta, ev.markup);
                    // Refresh the history cache silently so the next page load is instant.
                    apiFetch("/sessions/" + encodeURIComponent(sessionId) + "/history?render=true").then(d => {
                        if (!d || sessionId !== _sessionId) return;
                        if (typeof d.title === "string") {
                            _setChatPanelTitle(_resolveSessionTitle(_sessionId, d.title));
                        }
                        if (Array.isArray(d.turns)) {
                            try { localStorage.setItem(HISTORY_PREFIX + sessionId, JSON.stringify(d.turns)); } catch (_) {}
                        }
                    });
                }
            } else if (ev.type === "error") {
                removeThinking(runId);
                appendChatMessage("agent", "[Error: " + ev.message + "]");
            } else if (ev.type === "rename_session") {
                // Same chat, file renamed - update routing ID and title in-place; no history replay.
                sessionId = ev.session_id;
                _sessionId = ev.session_id;
                _setChatPanelTitle(_resolveSessionTitle(ev.session_id, ev.name));
                _loadCompletions();
            } else if (ev.type === "switch_session") {
                sessionId = ev.session_id;
                _applySessionSwitch(ev.session_id, ev.name || "");
            } else if (ev.type === "done") {
                closeRun();
                refreshQueue();
            }
        } catch (err) {
            console.warn("run event parse error", err);
        }
    };

    es.onerror = () => {
        closeRun();
        if (sessionId === _sessionId) _loadSessionHistory(sessionId, true);
    };
}

// ----------------------------------------------------------------------------------------------------

function _renderSessionTurns(turns) {
    for (const turn of turns) {
        if (!turn || typeof turn.content !== "string") continue;
        if (turn.role === "user") {
            appendChatMessage("user", turn.content);
        } else if (turn.role === "assistant") {
            appendChatMessage("agent", turn.content, responseMetrics(turn.telemetry), turn.markup);
        }
    }
}

async function _loadSessionHistory(sessionId, refresh = false) {
    const revision = ++_historyRevision;
    clearTimeout(_replyTimer);
    _setChatPanelTitle(_resolveSessionTitle(sessionId, _sessionTitle));
    // Render from cache immediately so the panel is populated before the network responds.
    const cacheKey = HISTORY_PREFIX + sessionId;
    const cached = (() => { try { const r = localStorage.getItem(cacheKey); return r ? JSON.parse(r) : null; } catch (_) { return null; } })();
    if (!refresh && Array.isArray(cached)) {
        _renderSessionTurns(cached);
    }

    const path = "/sessions/" + encodeURIComponent(sessionId) + "/history?render=true";
    const current = () => revision === _historyRevision && sessionId === _sessionId;
    async function load(polling) {
        if (!current()) return;
        const data = await apiFetch(path + (polling ? "&wait_for_reply=true" : ""));
        if (!current()) return;
        if (!data) {
            if (polling) _replyTimer = setTimeout(() => load(true), POLL_QUEUE_MS);
            return;
        }
        if (typeof data.title === "string") {
            _setChatPanelTitle(_resolveSessionTitle(sessionId, data.title));
        }
        const pending = data.status === "waiting_agent" || data.status === "agent_processing";
        if (Array.isArray(data.turns) && !_liveRuns.size) {
            const json = JSON.stringify(data.turns);
            try { localStorage.setItem(cacheKey, json); } catch (_) {}
            if (refresh || polling || json !== JSON.stringify(cached)) {
                clearChatPanel();
                _renderSessionTurns(data.turns);
            }
        }
        if (pending || (polling && _liveRuns.size)) {
            if (!_liveRuns.size) {
                appendThinking("restored", data.status === "waiting_agent" ? "queued..." : "thinking...");
            }
            _replyTimer = setTimeout(() => load(true), POLL_QUEUE_MS);
        } else {
            removeThinking("restored");
        }
    }
    await load(false);
}

// ====================================================================================================
// MARK: SUBMIT PROMPT
// ====================================================================================================

async function _loadHistory() {
    const data = await apiFetch("/sessions/" + encodeURIComponent(_sessionId) + "/input-history");
    if (data && Array.isArray(data.entries)) {
        _inputHistory = data.entries;
    }
}

async function _pushHistory(text) {
    // Optimistic local update so Up-arrow works immediately.
    // Erase-dups: remove any prior occurrence then append so each entry appears only once.
    const idx = _inputHistory.lastIndexOf(text);
    if (idx !== -1) _inputHistory.splice(idx, 1);
    _inputHistory.push(text);
    if (_inputHistory.length > 20) _inputHistory.shift();
    // Persist to server (fire-and-forget; refresh local list from response).
    const data = await apiFetch("/sessions/" + encodeURIComponent(_sessionId) + "/input-history", {
        method:  "POST",
        headers: { "Content-Type": "application/json" },
        body:    JSON.stringify({ text }),
    });
    if (data && Array.isArray(data.entries)) {
        _inputHistory = data.entries;
    }
}

function submitPrompt() {
    const text = dom.input().value.trim();
    if (!text) return;
    _hideSuggest();

    // Slash commands are handled directly by the server and don't need inference.
    const isSlash = text.startsWith("/");
    if (!isSlash && !_llmReachable) {
        appendChatMessage("agent", "[Inference unavailable - prompt discarded]");
        dom.input().value = "";
        return;
    }

    // Clear input and reset history cursor immediately so the user can keep typing.
    dom.input().value = "";
    _clearInputDraft();
    _resizeTextarea();
    _historyIdx = -1;
    _historyDraft = null;

    // Dispatch immediately so the Python queue reflects the real prompt backlog.
    _dispatchPrompt(text);
}

async function _dispatchPrompt(text) {
    const sessionId = _sessionId;
    // The endpoint dispatches slash commands directly and persists regular prompts through KoreChat.
    const data = await apiFetch("/sessions/" + encodeURIComponent(_sessionId) + "/prompt", {
        method:  "POST",
        headers: { "Content-Type": "application/json" },
        body:    JSON.stringify({ prompt: text, agent_version: AGENT_VERSION }),
    });
    _pushHistory(text);
    refreshQueue();
    if (!data) {
        appendChatMessage("user", text);
        appendChatMessage("agent", "[Error: could not reach API]");
        return;
    }
    if (sessionId === _sessionId) listenRun(data.run_id, sessionId);
}


// ====================================================================================================
// MARK: TAB COMPLETE
// ====================================================================================================

async function _loadCompletions() {
    const data = await apiFetch("/completions");
    if (!data) return;
    // The scoped endpoint returns names; also support versioned conversation rows.
    const sessions = (data.sessions || []).flatMap(item => {
        if (typeof item === "string") return [item];
        if (!item || Number(item.agent_version ?? 1) !== AGENT_VERSION) return [];
        const prefix = AGENT2 ? "webchat2_" : "webchat_";
        const id = item.external_id || "";
        if (id && !id.startsWith(prefix)) return [];
        const name = item.subject?.trim() || item.name || id.slice(prefix.length);
        return name ? [name] : [];
    });
    _completions = { ...data, sessions };
}

// Parse the current input value and return the completion context, or null.
// Returns { pool, prefix, base } where:
//   pool   - string[] of all candidates for this slot
//   prefix - the partial text the user has typed (used for filtering)
//   base   - everything in the input before the partial text
function _parseSuggestContext(value) {
    if (!value.startsWith("/")) return null;

    const firstSpace = value.indexOf(" ");

    // Slot 0: still typing the command name (no space yet).
    if (firstSpace === -1) {
        return { pool: _ALL_COMMANDS, prefix: value, base: "" };
    }

    const cmd  = value.slice(0, firstSpace);   // e.g. "/chat"
    const rest = value.slice(firstSpace + 1);  // everything after first space
    if (AGENT2 && V1_COMMANDS.includes(cmd)) return null;

    if (cmd === "/chat" || cmd === "/session") {
        const subSpace = rest.indexOf(" ");
        if (subSpace === -1) {
            // Slot 1: completing the sub-command.
            return { pool: _CHAT_SUBS, prefix: rest, base: `${cmd} ` };
        }
        const sub      = rest.slice(0, subSpace);
        const arg1Base = value.slice(0, firstSpace + 1 + subSpace + 1);  // "/chat sub "
        const arg1Text = value.slice(arg1Base.length);

        if (sub === "resume" || sub === "delete") {
            return { pool: _completions.sessions, prefix: arg1Text.trimEnd(), base: arg1Base };
        }
        if (sub === "resumecopy") {
            // Only complete the first argument (the source session name).
            if (arg1Text.indexOf(" ") === -1) {
                return { pool: _completions.sessions, prefix: arg1Text.trimEnd(), base: arg1Base };
            }
            // Second arg is a new name - no completion.
            return null;
        }
        return null;
    }

    if (cmd === "/shadow" && !rest.includes(" ")) {
        return { pool: Object.keys(_SHADOW_HINTS), prefix: rest, base: "/shadow " };
    }

    if (cmd === "/workspace") {
        return { pool: _WORKSPACE_SUBS, prefix: rest, base: "/workspace " };
    }

    if (cmd === "/workflow") {
        const subSpace = rest.indexOf(" ");
        if (subSpace === -1) {
            return { pool: _WORKFLOW_SUBS, prefix: rest.trimEnd(), base: "/workflow " };
        }
        const sub = rest.slice(0, subSpace).toLowerCase();
        const arg1Base = value.slice(0, firstSpace + 1 + subSpace + 1);
        const arg1Text = value.slice(arg1Base.length);
        if ((sub === "import" || sub === "inspect") && !arg1Text.includes(" ")) {
            return { pool: _completions.workflow_names, prefix: arg1Text.trimEnd(), base: arg1Base };
        }
        return null;
    }

    if (cmd === "/tools") {
        if (!rest.includes(" ")) {
            return { pool: _TOOLS_SUBS, prefix: rest.trimEnd(), base: "/tools " };
        }
        return null;
    }

    if (cmd === "/comms") {
        const words = rest.trimStart().split(/\s+/);
        if (!rest.trim()) {
            return { pool: _COMMS_SUBS, prefix: "", base: "/comms " };
        }
        if (words.length === 1 && !rest.endsWith(" ")) {
            return { pool: _COMMS_SUBS, prefix: words[0], base: "/comms " };
        }
        if (words[0] !== "delivery") return null;
        if (words.length === 1 && rest.endsWith(" ")) {
            return { pool: _COMMS_DELIVERY_SUBS, prefix: "", base: "/comms delivery " };
        }
        if (words.length === 2 && !rest.endsWith(" ")) {
            return { pool: _COMMS_DELIVERY_SUBS, prefix: words[1], base: "/comms delivery " };
        }
        if (words[1] !== "bind") return null;
        const usedOptions = new Set(words.filter((word) => word.startsWith("--")));
        const pool = _COMMS_BIND_OPTIONS.filter((option) => !usedOptions.has(option));
        const lastWord = rest.endsWith(" ") ? "" : words[words.length - 1];
        const base = rest.endsWith(" ") ? `${value}` : value.slice(0, value.length - lastWord.length);
        return { pool, prefix: lastWord, base };
    }

    return null;
}

function _updateSuggest() {
    const ctx = _parseSuggestContext(dom.input().value);
    if (!ctx) { _hideSuggest(); return; }

    const pfx  = ctx.prefix.toLowerCase();
    const items = ctx.pool.filter(s => s.toLowerCase().startsWith(pfx));

    if (items.length === 0) { _hideSuggest(); return; }

    _suggestItems = items;
    _suggestBase  = ctx.base;
    _suggestIdx   = -1;
    _renderSuggest();
}

function _renderSuggest() {
    const el = $("slash-suggest");
    if (!el) return;

    el.innerHTML = "";
    _suggestItems.forEach((item, i) => {
        const row = document.createElement("div");
        row.className  = "suggest-item" + (i === _suggestIdx ? " active" : "");
        row.textContent = item;
        if (!_suggestBase && item === "/shadow") {
            row.title = "Compare tool choices without changing execution. Use on, off or status. Defaults to status.";
        }
        if (_suggestBase === "/shadow ") {
            const hint = document.createElement("span");
            hint.className   = "suggest-hint";
            hint.textContent = _SHADOW_HINTS[item];
            row.title        = hint.textContent;
            row.appendChild(hint);
        }
        row.addEventListener("mousedown", e => {
            e.preventDefault();   // prevent textarea from losing focus
            _selectSuggest(i);
        });
        el.appendChild(row);
    });

    // Position fixed, sitting immediately above the textarea.
    // Width: longest item in ch units (monospace) + padding allowance, capped at textarea width.
    const rect      = dom.input().getBoundingClientRect();
    const longest   = _suggestItems.reduce((m, s) => Math.max(m, s.length), 0);
    const fitWidth  = _suggestBase === "/shadow " ? 520 : longest * 7.5 + 56;
    el.style.left   = rect.left + "px";
    el.style.width  = Math.min(fitWidth, rect.width) + "px";
    el.style.bottom = (window.innerHeight - rect.top) + "px";
    el.removeAttribute("hidden");
}

function _hideSuggest() {
    const el = $("slash-suggest");
    if (el) el.setAttribute("hidden", "");
    _suggestItems = [];
    _suggestIdx   = -1;
}

function _selectSuggest(idx) {
    const item = _suggestItems[idx];
    if (item === undefined) return;
    dom.input().value = _suggestBase + item + " ";
    _hideSuggest();
    dom.input().focus();
    // Chain: re-evaluate so the next dropdown level appears immediately.
    _updateSuggest();
}

// ====================================================================================================
// MARK: KEYBOARD HANDLER
// ====================================================================================================

function onInputKeydown(e) {
    // --- Tab: open or cycle the suggestion dropdown. ---
    if (e.key === "Tab") {
        e.preventDefault();
        if (_suggestItems.length > 0) {
            if (_suggestIdx >= 0) {
                _selectSuggest(_suggestIdx);
            } else {
                _suggestIdx = 0;
                _renderSuggest();
            }
        } else {
            _updateSuggest();
            if (_suggestItems.length === 1) _selectSuggest(0);
        }
        return;
    }

    // --- Escape: close the dropdown. ---
    if (e.key === "Escape") {
        if (_suggestItems.length > 0) {
            e.preventDefault();
            _hideSuggest();
            return;
        }
    }

    // --- Enter: select highlighted suggestion, or submit prompt. ---
    if (e.key === "Enter" && !e.shiftKey) {
        if (_suggestItems.length > 0 && _suggestIdx >= 0) {
            e.preventDefault();
            _selectSuggest(_suggestIdx);
            return;
        }
        e.preventDefault();
        submitPrompt();
        return;
    }

    // --- ArrowDown: navigate suggestion dropdown, else history. ---
    if (e.key === "ArrowDown") {
        if (_suggestItems.length > 0) {
            e.preventDefault();
            _suggestIdx = Math.min(_suggestIdx + 1, _suggestItems.length - 1);
            _renderSuggest();
            return;
        }
        // History navigation (existing behaviour).
        if (_historyIdx === -1) return;
        e.preventDefault();
        if (_historyIdx < _inputHistory.length - 1) {
            _historyIdx++;
            dom.input().value = _inputHistory[_historyIdx];
        } else {
            _historyIdx = -1;
            dom.input().value = _historyDraft ?? _restoreInputDraft();
            _historyDraft = null;
        }
        _resizeTextarea();
        const elD = dom.input();
        elD.setSelectionRange(elD.value.length, elD.value.length);
        return;
    }

    // --- ArrowUp: navigate suggestion dropdown, else history. ---
    if (e.key === "ArrowUp") {
        if (_suggestItems.length > 0) {
            e.preventDefault();
            _suggestIdx = _suggestIdx > 0 ? _suggestIdx - 1 : -1;
            _renderSuggest();
            return;
        }
        // History navigation (existing behaviour).
        if (_inputHistory.length === 0) return;
        e.preventDefault();
        if (_historyIdx === -1) {
            _historyDraft = dom.input().value;
            _saveInputDraft(_historyDraft);
            _historyIdx = _inputHistory.length - 1;
        } else if (_historyIdx > 0) {
            _historyIdx--;
        }
        dom.input().value = _inputHistory[_historyIdx];
        _resizeTextarea();
        const elU = dom.input();
        elU.setSelectionRange(elU.value.length, elU.value.length);
        return;
    }
}

function onInputChange() {
    // Update the suggestion dropdown on every keystroke.
    _updateSuggest();
    // Grow the textarea to fit its content.
    _resizeTextarea();
}

function _resizeTextarea() {
    const ta = dom.input();
    // Input panel now owns textarea sizing; keep it matched to panel height.
    ta.style.height = "100%";
    ta.style.overflowY = "auto";
}

// ====================================================================================================
// MARK: POLLING INTERVALS
// ====================================================================================================

function startPolling() {
    refreshLlmStatus();
    refreshQueue();
    refreshLatestLogFile();
    _loadCompletions();

    setInterval(refreshLlmStatus,     POLL_LLM_MS);
    setInterval(refreshQueue,         POLL_QUEUE_MS);
    setInterval(refreshLatestLogFile, POLL_LATEST_LOG_MS);
    setInterval(_loadCompletions,     30_000);
}

// ====================================================================================================
// MARK: INIT
// ====================================================================================================

function init() {
    initTopbar({ currentService: SERVICE, urls: window.__koreSuiteUrls || {} });
    initAppBar({
        currentService: SERVICE,
        overline:       "Agent Control",
        brandLabel:     document.title,
        chips: [
            { label: "Host",    value: "", valueId: "llm-host",  tone: "info" },
            { label: "Model",   value: "", valueId: "llm-model", tone: "info" },
            { label: "Context", value: "", valueId: "llm-ctx",   tone: "info" },
        ],
        actions: [
            ...(AGENT2 ? [] : [
                { kind: "tag", id: "btn-tasks", action: "tasks", label: "persistent tasks", className: "kcui-tag kcui-tag--purple" },
            ]),
            { kind: "tag", id: "btn-skills-catalog", action: "skills-catalog", label: "skill catalog",  className: "kcui-tag kcui-tag--dim kcui-tag--skills-catalog" },
            { kind: "tag", id: "btn-reset-layout",   action: "reset-layout",   label: "default layout", className: "kcui-tag kcui-tag--dim" },
        ],
    });

    _restoreSessionUiState();
    const requestedSession = _consumeRequestedSession();
    if (requestedSession?.sessionId) {
        _sessionId = requestedSession.sessionId;
        _setChatPanelTitle(_resolveSessionTitle(requestedSession.sessionId, requestedSession.name), { persist: false });
    }
    _persistActiveSession();
    _restoreWrapState();

    // Initialise drag-resize splitters and apply stored layout.
    initSplitters();

    // Load per-conversation input history from the server for the current session.
    _loadHistory();

    // Read sandbox state from server and reflect it in the button.
    _initSandboxBtn();

    // Read web skills state from server and reflect it in the button.
    _initWebSkillsBtn();

    // Wire up input events.
    dom.input().addEventListener("keydown", onInputKeydown);
    dom.input().addEventListener("input", () => { _historyIdx = -1; _historyDraft = null; _saveInputDraft(dom.input().value); onInputChange(); });
    dom.input().addEventListener("blur",  () => { setTimeout(_hideSuggest, 120); });
    $("log-btn-up")?.addEventListener("click", () => { logNavStep(-1); });
    $("log-btn-down")?.addEventListener("click", () => { logNavStep(1); });
    $("log-btn-live")?.addEventListener("click", toggleLogLive);
    $("wrap-btn-log")?.addEventListener("click", () => { toggleWrap("log-body", "wrap-btn-log"); });
    $("sandbox-btn")?.addEventListener("click", toggleSandbox);
    $("webskills-btn")?.addEventListener("click", toggleWebSkills);
    $("wrap-btn-chat")?.addEventListener("click", () => { toggleWrap("chat-body", "wrap-btn-chat"); });
    if (!AGENT2) {
        $("btn-tasks")?.addEventListener("click", () => window.location.assign("/tasks"));
        $("make-persistent")?.addEventListener("click", makePersistent);
    }
    $("btn-skills-catalog")?.addEventListener("click", () => {
        window.location.href = "/skills-catalog";
    });
    $("btn-reset-layout")?.addEventListener("click", resetLayout);

    // Restore any in-progress draft from before the user navigated away.
    const _draft = _restoreInputDraft();
    if (_draft) {
        dom.input().value = _draft;
        _resizeTextarea();
        dom.input().focus();
    }
    dom.sendBtn().addEventListener("click", submitPrompt);
    _resizeTextarea();

    _chatScrollCtl = _createPanelScrollController(dom.chat(), { initialLive: true });
    _logScrollCtl  = _createPanelScrollController(dom.log(), {
        initialLive: true,
        allowAutoResume: false,
        onLiveChange: (live) => _setLiveBtn(live),
    });

    // Restore any existing chat session after a browser refresh.
    clearChatPanel();
    _loadSessionHistory(_sessionId);
    window.addEventListener("pageshow", event => {
        if (event.persisted && !_liveRuns.size) _loadSessionHistory(_sessionId, true);
    });

    let _resizeTimer = null;
    window.addEventListener("resize", () => {
        clearTimeout(_resizeTimer);
        _resizeTimer = setTimeout(() => {
            _resizeTextarea();
        }, 100);
    });

    // Start live log stream.
    startLogStream();

    // Start polling for status, queue, and tasks.
    startPolling();
}

document.addEventListener("DOMContentLoaded", init);
