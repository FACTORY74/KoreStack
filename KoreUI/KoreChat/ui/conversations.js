import { initPanels } from "/ui-elements/assets/js/panels.js";
import {
    AUTO_REFRESH_MS,
    PANEL_COLLAPSE_STORAGE_KEY,
    SIDEBAR_WIDTH_STORAGE_KEY,
    defaultKoreAgentBase,
    escHtml,
    formatDateTime,
    getDisplayStatus,
    pill,
} from "/ui/modules/helpers.js";

// ====================================================================================================
// KoreChat Debug UI - conversations.js
// ====================================================================================================
// Fetches data from the KoreChat REST API on the current origin and renders:
//   - Left sidebar: list of all conversations with key metadata
//   - Right pane:   selected conversation's full detail - metadata, background context,
//                   thread summary, scratchpad, messages, and events
//
// No external dependencies. Vanilla JS only.
// ====================================================================================================

"use strict";

// ====================================================================================================
// STATE
// ====================================================================================================

let _selectedId         = null;
let _selectedConv       = null;
let _autoInterval       = null;
let _sse                = null;   // EventSource for /stream push notifications
let _allConversations   = [];
let _listRequest        = 0;
let _detailRequest      = 0;
let _retentionDays      = null;
let _retentionBusy      = false;

const DELETION_NOTICE = "Deletion permanently removes conversations from KoreChat and linked local records from KoreComms. Depending on each connection's settings, original emails may stay in the mailbox, move to Trash or be permanently deleted.";

// ====================================================================================================
// INIT
// ====================================================================================================

document.addEventListener("DOMContentLoaded", () => {
    // Server cleanup may have run while the tab was closed. Never restore cached content.
    for (const key of Object.keys(localStorage)) {
        if (key === "kc_conv_list" || key.startsWith("kc_detail_")) localStorage.removeItem(key);
    }
    const saved = Number(localStorage.getItem("kc_selected_id"));
    if (Number.isSafeInteger(saved) && saved > 0) _selectedId = saved;
    void refreshAll();
    initPanels({
        panelsEl:   document.getElementById("main-grid"),
        leftEl:     document.getElementById("sidebar"),
        splitterEl: document.getElementById("splitter"),
        minLeft:    160,
        maxLeft:    600,
        storageKey: SIDEBAR_WIDTH_STORAGE_KEY,
    });
    initPanelToggles();

    bindUiEvents();

    // Connect to the SSE push stream - this replaces the 5-second poll interval.
    // A 30-second fallback interval handles SSE gaps (reconnect window, etc.).
    const chk = document.getElementById("chk-auto");
    chk.checked = true;
    _connectSSE();
    _autoInterval = setInterval(refreshAll, AUTO_REFRESH_MS);

    // Also refresh immediately when the tab becomes visible again.
    document.addEventListener("visibilitychange", () => {
        if (!document.hidden) refreshAll();
    });
    window.addEventListener("focus", refreshAll);
});

function bindUiEvents() {
    document.getElementById("retention-days").addEventListener("change", saveRetention);
    document.getElementById("btn-cleanup").addEventListener("click", cleanupNow);

    document.getElementById("btn-create-conv").addEventListener("click", toggleNewConvForm);
    document.getElementById("btn-refresh")?.addEventListener("click", refreshAll);
    document.getElementById("new-conv-submit").addEventListener("click", createConversation);
    document.getElementById("new-conv-cancel").addEventListener("click", hideNewConvForm);
    document.getElementById("new-conv-name").addEventListener("keydown", e => {
        if (e.key === "Enter")  createConversation();
        if (e.key === "Escape") hideNewConvForm();
    });
    document.getElementById("agent-resume-btn").addEventListener("click", agentResume);
    document.getElementById("delete-conv-btn").addEventListener("click", deleteConversation);
    document.getElementById("compose-btn").addEventListener("click", sendMessage);
    document.getElementById("chk-auto")?.addEventListener("change", toggleAuto);
    document.getElementById("meta-table")?.addEventListener("click", onMetaTableClick);
    document.addEventListener("click", onPanelHeaderClick);

    document.getElementById("conv-list").addEventListener("click", (event) => {
        const row = event.target.closest(".conv-item[data-id]");
        if (!row) return;
        const id = Number.parseInt(row.dataset.id, 10);
        if (!Number.isNaN(id)) {
            selectConversation(id);
        }
    });

    document.getElementById("compose-text").addEventListener("keydown", (event) => {
        if (event.key === "Enter" && !event.shiftKey) {
            event.preventDefault();
            sendMessage();
        }
    });
}

// ====================================================================================================
// STATUS
// ====================================================================================================

async function loadStatus() {
    try {
        const r = await fetch("/status");
        if (!r.ok) { throw new Error(`HTTP ${r.status}`); }
        await r.json();
        document.getElementById("status-label").textContent = "connected";
    } catch {
        document.getElementById("status-label").textContent = "offline";
    }
}

// ====================================================================================================
// CONVERSATION LIST
// ====================================================================================================

async function loadConversations() {
    const request = ++_listRequest;
    try {
        const r = await fetch("/api/conversations?limit=500");
        if (!r.ok) { throw new Error(`HTTP ${r.status}`); }
        const rows = await r.json();
        if (request !== _listRequest) return;
        _allConversations = rows;
        if (_selectedId !== null && rows.length < 500 && !rows.some(c => c.id === _selectedId)) {
            clearSelection();
        }
        renderConversationListState();
    } catch (e) {
        console.error("loadConversations:", e);
    }
}

function clearSelection() {
    ++_detailRequest;
    if (Number(localStorage.getItem("kc_selected_id")) === _selectedId) {
        localStorage.removeItem("kc_selected_id");
    }
    _selectedId = null;
    _selectedConv = null;
    document.getElementById("compose-text").value = "";
    document.getElementById("detail").hidden = true;
    document.getElementById("detail-empty").hidden = false;
}

function removeConversations(ids) {
    ++_listRequest;
    const deleted = new Set(ids.map(Number));
    _allConversations = _allConversations.filter(c => !deleted.has(c.id));
    if (deleted.has(_selectedId)) clearSelection();
    renderConversationListState();
}

function renderConversationListState() {
    renderConvList(_allConversations);
}

function renderConvList(conversations) {
    const el = document.getElementById("conv-list");
    document.getElementById("conv-count").textContent = conversations.length;

    if (conversations.length === 0) {
        el.innerHTML = "<div class='empty-note'>No conversations.</div>";
        return;
    }

    // Sort by last_activity_at descending
    const sorted = [...conversations].sort((a, b) =>
        (b.last_activity_at || "").localeCompare(a.last_activity_at || "")
    );

    el.innerHTML = sorted.map(c => {
        const subject  = c.subject || "(no subject)";
        const selected = c.id === _selectedId ? " selected" : "";
        const ts       = formatDateTime(c.last_activity_at);
        const displayStatus = getDisplayStatus(c.status);
        return `
<div class="conv-item${selected}" data-id="${c.id}">
    <div class="conv-item-top">
        <span class="conv-id">#${c.id}</span>
        <span class="conv-subject">${escHtml(subject)}</span>
    </div>
    <div class="conv-item-mid">
        ${pill(displayStatus.label)}
        ${pill(c.profile)}
        ${pill(c.agent_version === 2 ? "Agent2" : "Agent")}
        ${pill(Number(c.protected) === 1 ? "Protected" : "Unprotected")}
    </div>
    <div class="conv-item-bot">${ts}</div>
</div>`;
    }).join("");
}

// ====================================================================================================
// CONVERSATION DETAIL
// ====================================================================================================

async function selectConversation(id) {
    if (_selectedId !== id) {
        clearSelection();
        _selectedId = id;
        localStorage.setItem("kc_selected_id", id);
        renderConversationListState();
    }
    const request = ++_detailRequest;

    try {
        const r = await fetch(`/api/conversations/${id}/detail`);
        if (request !== _detailRequest) return;
        if (r.status === 404) {
            removeConversations([id]);
            await loadConversations();
            return;
        }
        if (!r.ok) throw new Error(`HTTP ${r.status}`);
        const data = await r.json();
        if (request !== _detailRequest || data.conversation?.id !== id) return;
        _renderDetail(data);
        document.getElementById("detail-empty").hidden = true;
        document.getElementById("detail").hidden = false;
    } catch (e) {
        console.error("selectConversation:", e);
    }
}

function _renderDetail(data) {
    const id   = _selectedId;
    const conv = data.conversation;
    const msgs = data.messages;
    const evts = data.events;

    if (conv) {
        _selectedConv = conv;
        renderMeta(conv);
        renderToolsActive(conv.tools_active || []);
        renderBackground(conv.background_context || "");
        renderSummary(conv.thread_summary || "");
        renderWorkingData(conv.working_data || {});
        renderInputHistory(conv.input_history || []);
    }
    document.querySelectorAll(".conv-item").forEach(el => {
        el.classList.toggle("selected", parseInt(el.dataset.id) === id);
    });
    renderMessages(msgs);
    renderEvents(evts);
}

function initPanelToggles() {
    const collapsed = _loadCollapsedPanels();
    document.querySelectorAll("[data-panel-header]").forEach((header) => {
        const panel = header.parentElement;
        if (!panel?.id) return;
        header.setAttribute("role", "button");
        header.setAttribute("tabindex", "0");
        _setPanelCollapsed(panel, collapsed.includes(panel.id));
        header.addEventListener("keydown", (event) => {
            if (event.target.closest("button, input, select, label, a") && event.target !== header) return;
            if (event.key !== "Enter" && event.key !== " ") return;
            event.preventDefault();
            _togglePanel(panel);
        });
    });
}

function onPanelHeaderClick(event) {
    const header = event.target.closest("[data-panel-header]");
    if (!header) return;
    if (event.target.closest("button, input, select, label, a")) return;
    const panel = header.parentElement;
    if (!panel?.id) return;
    _togglePanel(panel);
}

function _loadCollapsedPanels() {
    try {
        const raw = JSON.parse(localStorage.getItem(PANEL_COLLAPSE_STORAGE_KEY) || "[]");
        return Array.isArray(raw) ? raw : [];
    } catch (_) {
        return [];
    }
}

function _saveCollapsedPanels() {
    const collapsed = Array.from(document.querySelectorAll(".is-collapsed[id]")).map((panel) => panel.id);
    try {
        localStorage.setItem(PANEL_COLLAPSE_STORAGE_KEY, JSON.stringify(collapsed));
    } catch (_) {}
}

function _setPanelCollapsed(panel, collapsed) {
    panel.classList.toggle("is-collapsed", collapsed);
    const header = panel.querySelector("[data-panel-header]");
    header?.setAttribute("aria-expanded", collapsed ? "false" : "true");
}

function _togglePanel(panel) {
    _setPanelCollapsed(panel, !panel.classList.contains("is-collapsed"));
    _saveCollapsedPanels();
}

// ====================================================================================================
// META TABLE
// ====================================================================================================

function _protectUntilLabel(conv) {
    const isProtected = Number(conv.protected || 0) === 1;
    if (isProtected) return "Protected";
    const lastActivity = conv.last_activity_at;
    if (!lastActivity) return "(unknown)";
    if (_retentionDays === null) return "(retention unavailable)";
    const expiryMs = new Date(lastActivity).getTime() + _retentionDays * 86_400_000;
    if (isNaN(expiryMs)) return "(unknown)";
    return "Eligible after " + formatDateTime(new Date(expiryMs).toISOString());
}

function renderMeta(conv) {
    const displayStatus = getDisplayStatus(conv.status);
    const isProtected = Number(conv.protected || 0) === 1;
    const protectedButton = `<button type="button" id="meta-protected-toggle" class="kcui-tag ${isProtected ? "kcui-tag--success" : "kcui-tag--warning"}" data-protected="${isProtected ? 1 : 0}" title="Toggle protected">${isProtected ? "Yes" : "No"}</button>`;
    const nameRow = `<div class="meta-name-row"><input class="meta-name-input" id="meta-name-input" type="text" value="${escHtml(conv.subject || '')}" autocomplete="off"><button id="meta-name-apply" class="kcui-tag kcui-tag--dim" type="button">apply</button></div>`;
    const rows = [
        ["id",              conv.id],
        ["name",            nameRow],
        ["status",          pill(displayStatus.label)],
        ["profile",         pill(conv.profile)],
        ["agent",           pill(conv.agent_version === 2 ? "KoreAgent2" : "KoreAgent")],
        ["protected",       `<span class="meta-protected-row">${protectedButton}<span class="meta-protected-until">${escHtml(_protectUntilLabel(conv))}</span></span>`],
        ["turn_count",      conv.turn_count ?? 0],
        ["token_estimate",  (conv.token_estimate ?? 0).toLocaleString()],
        ["last_activity_at",formatDateTime(conv.last_activity_at)],
        ["created_at",      formatDateTime(conv.created_at)],
        ["updated_at",      formatDateTime(conv.updated_at)],
    ];
    const midpoint = Math.ceil(rows.length / 2);
    document.getElementById("meta-table").innerHTML =
        renderMetaColumn(rows.slice(0, midpoint)) +
        renderMetaColumn(rows.slice(midpoint));
}

function renderToolsActive(tools) {
    const items = Array.isArray(tools) ? tools.filter(Boolean) : [];
    document.getElementById("tools-count").textContent = items.length;
    document.getElementById("tools-empty").hidden = items.length > 0;
    const list = document.getElementById("tools-active-list");
    if (items.length === 0) {
        list.innerHTML = "<div class='empty-note'>No active tools for this conversation.</div>";
        return;
    }
    list.innerHTML = items.map((toolName) => `<span class="tools-active-tag">${escHtml(toolName)}</span>`).join("");
}

function renderMetaColumn(rows) {
    return `<table class="kv-table meta-col">${rows.map(([k, v]) => `<tr><td>${k}</td><td>${v}</td></tr>`).join("")}</table>`;
}

async function onMetaTableClick(event) {
    if (_selectedId === null) return;

    const protectedBtn = event.target.closest("#meta-protected-toggle");
    if (protectedBtn) {
        const current = String(protectedBtn.dataset.protected || "0") === "1";
        const next = !current;
        protectedBtn.disabled = true;
        try {
            const resp = await fetch(`/api/conversations/${_selectedId}`, {
                method: "PATCH",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ protected: next }),
            });
            if (!resp.ok) {
                const err = await resp.text().catch(() => "");
                throw new Error(`HTTP ${resp.status}: ${err}`);
            }
            await refreshAll();
        } catch (e) {
            console.error("toggleProtected:", e);
            await window.kcuiAlert("Protected Toggle Failed", e.message);
        } finally {
            protectedBtn.disabled = false;
        }
        return;
    }

    const applyBtn = event.target.closest("#meta-name-apply");
    if (applyBtn) {
        const input = document.getElementById("meta-name-input");
        const subject = (input?.value || "").trim();
        if (!subject) return;
        applyBtn.disabled = true;
        try {
            const resp = await fetch(`/api/conversations/${_selectedId}`, {
                method:  "PATCH",
                headers: { "Content-Type": "application/json" },
                body:    JSON.stringify({ subject }),
            });
            if (!resp.ok) {
                const err = await resp.text().catch(() => "");
                throw new Error(`HTTP ${resp.status}: ${err}`);
            }
            await refreshAll();
        } catch (e) {
            console.error("renameConversation:", e);
            await window.kcuiAlert("Rename Failed", e.message);
        } finally {
            applyBtn.disabled = false;
        }
    }
}

// ====================================================================================================
// BACKGROUND CONTEXT
// ====================================================================================================

function renderBackground(text) {
    document.getElementById("sec-bg").classList.toggle("is-empty", text.length === 0);
    document.getElementById("bg-empty").hidden = text.length > 0;
    document.getElementById("bg-text").textContent = text;
}

// ====================================================================================================
// THREAD SUMMARY
// ====================================================================================================

function renderSummary(text) {
    document.getElementById("sec-summary").classList.toggle("is-empty", text.length === 0);
    document.getElementById("summary-empty").hidden = text.length > 0;
    document.getElementById("summary-text").textContent = text;
}

// ====================================================================================================
// WORKING DATA
// ====================================================================================================

const SCRATCHPAD_PREVIEW_LIMIT = 96;

function renderWorkingData(workingData) {
    let data = workingData;
    if (typeof data === "string") {
        try { data = JSON.parse(data); } catch { data = {}; }
    }
    data = data || {};
    const values = data.values && typeof data.values === "object" ? data.values : {};
    const collections = data.collections && typeof data.collections === "object" ? data.collections : {};
    const valueKeys = Object.keys(values);
    const collectionKeys = Object.keys(collections);
    const empty = valueKeys.length + collectionKeys.length === 0;
    document.getElementById("working-data-empty").hidden = !empty;
    const sections = [];
    if (valueKeys.length) {
        sections.push(`<div class="working-data-group">Values</div>` + valueKeys.map(k => _renderScratchpadEntry(k, values[k])).join(""));
    }
    if (collectionKeys.length) {
        sections.push(`<div class="working-data-group">Collections</div>` + collectionKeys.map(k => _renderScratchpadEntry(k, collections[k])).join(""));
    }
    document.getElementById("working-data-list").innerHTML = sections.join("");
}

function _renderScratchpadEntry(key, value) {
    const analysis = _scratchpadAnalyzeValue(key, value);
    const type = analysis.type;
    const detailText = analysis.detailText;
    const compactText = _scratchpadCompactText(analysis.summaryValue);
    const preview = _scratchpadPreviewText(key, analysis.summaryValue, type, compactText);
    const meta = _scratchpadMetaText(analysis.summaryValue, type, analysis.charCount);
    const previewHtml = preview ? `&quot;${escHtml(preview)}&quot;` : `<span class="scratchpad-preview-empty">(empty)</span>`;

    return `
<details class="scratchpad-entry scratchpad-entry--${type}">
    <summary class="scratchpad-summary">
        <span class="scratchpad-key">${escHtml(key)}</span>
        <span class="scratchpad-preview">${previewHtml}</span>
        <span class="scratchpad-meta">${escHtml(meta)}</span>
    </summary>
    <pre class="scratchpad-content">${escHtml(detailText)}</pre>
</details>`;
}

function _scratchpadAnalyzeValue(key, value) {
    if (typeof value === "string") {
        const parsed = _scratchpadParseJsonObject(value);
        if (parsed !== null) {
            return {
                type: _scratchpadValueType(key, parsed),
                summaryValue: parsed,
                detailText: _scratchpadDetailText(parsed),
                charCount: value.length,
            };
        }
    }

    const detailText = _scratchpadDetailText(value);
    return {
        type: _scratchpadValueType(key, value),
        summaryValue: value,
        detailText,
        charCount: detailText.length,
    };
}

function _scratchpadParseJsonObject(text) {
    const trimmed = String(text || "").trim();
    if (!trimmed || (trimmed[0] !== "{" && trimmed[0] !== "[")) return null;
    try {
        const parsed = JSON.parse(trimmed);
        if (parsed && typeof parsed === "object") return parsed;
    } catch (_) { /* ignore */ }
    return null;
}

function _scratchpadValueType(key, value) {
    if (typeof value === "string") return "string";
    if (Array.isArray(value)) return "array";
    if (value && typeof value === "object") {
        if (_looksLikeDataset(value)) return "dataset";
        return "object";
    }
    if (value === null || value === undefined) return "empty";
    return typeof value;
}

function _looksLikeDataset(value) {
    if (!value || typeof value !== "object" || Array.isArray(value)) return false;
    if (Object.prototype.hasOwnProperty.call(value, "dataset_id")) return true;
    if (Array.isArray(value.records)) {
        return Array.isArray(value.fields)
            || Array.isArray(value.schema)
            || typeof value.count === "number"
            || typeof value.total_count === "number"
            || typeof value.returned === "number";
    }
    return false;
}

function _scratchpadDetailText(value) {
    if (value === null || value === undefined) return "";
    if (typeof value === "string") return value;
    try {
        return JSON.stringify(value, null, 2);
    } catch (_) {
        return String(value);
    }
}

function _scratchpadCompactText(value) {
    if (value === null || value === undefined) return "";
    if (typeof value === "string") return value;
    try {
        return JSON.stringify(value);
    } catch (_) {
        return String(value);
    }
}

function _scratchpadPreviewText(key, value, type, compactText) {
    if (type === "string") return _scratchpadExcerpt(compactText);
    if (type === "dataset") {
        const datasetName = typeof value?.name === "string" && value.name.trim() ? value.name.trim() : key;
        const fields = Array.isArray(value?.fields) ? value.fields : (Array.isArray(value?.schema) ? value.schema : []);
        const fieldPreview = fields.length ? `: ${fields.slice(0, 4).join(", ")}${fields.length > 4 ? ", ..." : ""}` : "";
        return _scratchpadExcerpt(`${datasetName}${fieldPreview}`);
    }
    if (type === "empty") return "";
    return _scratchpadExcerpt(_scratchpadOneLine(compactText));
}

function _scratchpadMetaText(value, type, charCountRaw) {
    const charCount = Number(charCountRaw || 0).toLocaleString("en-GB");
    if (type === "string") return `[string ${charCount} characters]`;
    if (type === "dataset") return `[dataset ${_scratchpadDatasetRowCount(value)} rows, ${charCount} characters]`;
    if (type === "array") return `[array ${value.length} items, ${charCount} characters]`;
    if (type === "object") return `[object ${Object.keys(value || {}).length} keys, ${charCount} characters]`;
    if (type === "empty") return "[empty]";
    return `[${type} ${charCount} characters]`;
}

function _scratchpadDatasetRowCount(value) {
    if (!value || typeof value !== "object") return 0;
    if (typeof value.total_count === "number") return value.total_count;
    if (typeof value.count === "number") return value.count;
    if (Array.isArray(value.records)) return value.records.length;
    if (typeof value.returned === "number") return value.returned;
    return 0;
}

function _scratchpadExcerpt(text, limit = SCRATCHPAD_PREVIEW_LIMIT) {
    const normalized = _scratchpadOneLine(text);
    if (!normalized) return "";
    if (normalized.length <= limit) return normalized;
    return normalized.slice(0, Math.max(0, limit - 3)).trimEnd() + "...";
}

function _scratchpadOneLine(text) {
    return String(text || "").replace(/\s+/g, " ").trim();
}

// ====================================================================================================
// INPUT HISTORY
// ====================================================================================================

function renderInputHistory(entries) {
    const list  = document.getElementById("history-list");
    const count = document.getElementById("history-count");
    const empty = document.getElementById("history-empty");
    const items = Array.isArray(entries) ? entries : [];
    count.textContent = items.length;
    empty.hidden      = items.length > 0;
    // Render newest-first so the most recent prompt is at the top.
    list.innerHTML    = items.slice().reverse().map(e =>
        `<li class="history-item">${escHtml(e)}</li>`
    ).join("");
}

// ====================================================================================================
// MESSAGES
// ====================================================================================================
// COMPOSE
// ====================================================================================================

async function sendMessage() {
    if (_selectedId === null) return;
    const input  = document.getElementById("compose-text");
    const dirSel = document.getElementById("compose-direction");
    const btn    = document.getElementById("compose-btn");

    const text      = input.value.trim();
    const direction = dirSel.value;
    if (!text) return;

    input.disabled = true;
    btn.disabled   = true;

    try {
        // KoreChat is the sole durable input boundary.  Any inbound turn creates a
        // response-needed event for the shared Agent worker, regardless of its UI source.
        const resp = await fetch(`/api/conversations/${_selectedId}/messages`, {
            method:  "POST",
            headers: { "Content-Type": "application/json" },
            body:    JSON.stringify({
                direction,
                content:        text,
                sender_display: "debug-ui",
            }),
        });
        if (!resp.ok) {
            const err = await resp.text();
            console.error("sendMessage (KC) failed:", resp.status, err);
            return;
        }
        input.value = "";
        await refreshAll();
    } catch (e) {
        console.error("sendMessage:", e);
    } finally {
        input.disabled = false;
        btn.disabled   = false;
        input.focus();
    }
}

async function agentResume() {
    if (_selectedId === null || !_selectedConv) return;

    const agent = _selectedConv.agent_version === 2 ? "KoreAgent2" : "KoreAgent";
    const agentUrl = (window.__koreSuiteUrls || {})[agent.toLowerCase()];
    if (!agentUrl) {
        await window.kcuiAlert(`${agent} Unavailable`, `${agent} URL is not known. Is KoreStack running?`);
        return;
    }

    // Derive the display name the same way the server does (_display_name in slash_command_handlers_sessions.py).
    const subject    = String(_selectedConv.subject || "").trim();
    const externalId = String(_selectedConv.external_id || "");
    const name = subject
        || externalId.replace(/^webchat2?_/, "")
        || "";
    if (!name) {
        await window.kcuiAlert("Resume Failed", "This conversation has no name.");
        return;
    }

    const btn = document.getElementById("agent-resume-btn");
    btn.disabled = true;
    try {
        const base = agentUrl.replace(/\/$/, "");
        const resp = await fetch(`${base}/sessions/request-switch`, {
            method:  "POST",
            headers: { "Content-Type": "application/json" },
            body:    JSON.stringify({
                name,
                conversation_id: _selectedConv.id,
            }),
        });
        if (!resp.ok) {
            const err = await resp.text();
            throw new Error(`HTTP ${resp.status}: ${err}`);
        }
        window.location.href = agentUrl;
    } catch (e) {
        console.error("agentResume:", e);
        await window.kcuiAlert("Agent Resume Failed", e.message);
    } finally {
        btn.disabled = false;
    }
}

function confirmDeletion(title, message, confirmLabel) {
    // Escape does not reset the return value of a reused native dialog.
    const dialog = document.getElementById("kcui-confirm-dialog");
    if (dialog?.open) return false;
    if (dialog) dialog.returnValue = "";
    return window.kcuiConfirm(title, `${DELETION_NOTICE}\n\n${message}`, { confirmLabel });
}

async function deleteConversation() {
    if (_selectedId === null) return;

    const id  = _selectedId;
    const btn = document.getElementById("delete-conv-btn");
    const ok  = await confirmDeletion(
        "Delete Conversation",
        `Delete conversation #${id}?`,
        "Delete",
    );
    if (!ok) return;

    btn.disabled = true;
    try {
        const resp = await fetch(`/api/conversations/${id}`, { method: "DELETE" });
        if (!resp.ok && resp.status !== 404) {
            const err = await resp.text();
            throw new Error(`HTTP ${resp.status}: ${err}`);
        }

        removeConversations([id]);
        await loadConversations();
    } catch (e) {
        console.error("deleteConversation:", e);
        await window.kcuiAlert("Delete Failed", e.message);
    } finally {
        btn.disabled = false;
    }
}

function toggleNewConvForm() {
    const form = document.getElementById("new-conv-form");
    form.hidden = !form.hidden;
    if (!form.hidden) {
        const input = document.getElementById("new-conv-name");
        input.value = "";
        input.focus();
    }
}

function hideNewConvForm() {
    document.getElementById("new-conv-form").hidden = true;
}

async function createConversation() {
    const input = document.getElementById("new-conv-name");
    const subject = (input?.value || "").trim() || "New conversation";
    const submitBtn = document.getElementById("new-conv-submit");
    if (submitBtn) submitBtn.disabled = true;

    try {
        const resp = await fetch("/api/conversations", {
            method:  "POST",
            headers: { "Content-Type": "application/json" },
            body:    JSON.stringify({
                channel_type: "webchat",
                profile:      "admin",
                subject,
            }),
        });
        if (!resp.ok) {
            const err = await resp.text();
            throw new Error(`HTTP ${resp.status}: ${err}`);
        }

        hideNewConvForm();
        const conv = await resp.json();
        await loadConversations();
        await selectConversation(conv.id);
    } catch (e) {
        console.error("createConversation:", e);
        await window.kcuiAlert("Create Failed", e.message);
    } finally {
        if (submitBtn) submitBtn.disabled = false;
    }
}

async function renameConversation() {
    if (_selectedId === null) return;

    const current = _allConversations.find(c => c.id === _selectedId);
    const nextSubject = await window.kcuiPrompt('Rename conversation', {
        initial:  current?.subject || "",
        required: false,
    });
    if (nextSubject === null) return;

    try {
        const resp = await fetch(`/api/conversations/${_selectedId}`, {
            method:  "PATCH",
            headers: { "Content-Type": "application/json" },
            body:    JSON.stringify({ subject: nextSubject.trim() }),
        });
        if (!resp.ok) {
            const err = await resp.text();
            throw new Error(`HTTP ${resp.status}: ${err}`);
        }

        await refreshAll();
    } catch (e) {
        console.error("renameConversation:", e);
        await window.kcuiAlert("Rename Failed", e.message);
    }
}

// ====================================================================================================

function renderMessages(msgs) {
    document.getElementById("msg-count").textContent = msgs.length;

    if (msgs.length === 0) {
        document.getElementById("messages-body").innerHTML =
            "<div class='empty-note'>No messages.</div>";
        return;
    }

    document.getElementById("messages-body").innerHTML = msgs.map(m => {
        const deliveryIneligible = Number(m.delivery_eligible) === 0;
        const ts                 = formatDateTime(m.created_at);
        const tags               = _messageTags(m);
        return `
<div class="msg-row">
    <span class="msg-id">#${m.id}</span>
    <span class="msg-tags">${tags.map(pill).join("")}</span>
    <span class="msg-content">${escHtml(m.content)}</span>
    <span class="msg-time">${ts}</span>
    <span class="msg-flags">
        ${pill(m.status)}
        ${deliveryIneligible ? '<span class="kcui-tag kcui-tag--pill kcui-tag--dim">deliver ineligible</span>' : ""}
    </span>
</div>`;
    }).join("");
}

function _messageTags(message) {
    if (Array.isArray(message.tags)) return message.tags;
    try {
        const tags = JSON.parse(message.tags || "[]");
        if (Array.isArray(tags)) return tags;
    } catch (_) { /* fall through */ }
    return message.direction ? [message.direction] : [];
}

// ====================================================================================================
// EVENTS
// ====================================================================================================

function renderEvents(evts) {
    document.getElementById("evt-count").textContent = evts.length;

    if (evts.length === 0) {
        document.getElementById("events-body").innerHTML =
            "<div class='empty-note'>No events.</div>";
        return;
    }

    const hdr = `
<table class="evt-table">
<thead>
<tr>
    <th>#</th>
    <th>type</th>
    <th>status</th>
    <th>priority</th>
    <th>claimed_by</th>
    <th>created_at</th>
    <th>completed_at</th>
    <th>payload</th>
</tr>
</thead>
<tbody>
`;
    const rows = evts.map(e => {
        let payload = "";
        try {
            const p = typeof e.payload === "string" ? JSON.parse(e.payload) : e.payload;
            if (p && Object.keys(p).length > 0) {
                payload = escHtml(JSON.stringify(p, null, 2));
            }
        } catch { /* ignore */ }
        return `
<tr>
    <td class="mono">${e.id}</td>
    <td>${escHtml(e.event_type)}</td>
    <td>${pill(e.status)}</td>
    <td>${e.priority ?? 0}</td>
    <td class="evt-meta">${escHtml(e.claimed_by || "-")}</td>
    <td class="evt-meta evt-meta--nowrap">${formatDateTime(e.created_at)}</td>
    <td class="evt-meta evt-meta--nowrap">${formatDateTime(e.completed_at)}</td>
    <td><pre class="evt-payload">${payload}</pre></td>
</tr>`;
    }).join("");

    document.getElementById("events-body").innerHTML = hdr + rows + "</tbody></table>";
}

// ====================================================================================================
// REFRESH
// ====================================================================================================

async function refreshAll() {
    await Promise.all([
        loadStatus(),
        loadConversations(),
        loadRetention(),
        _selectedId !== null ? selectConversation(_selectedId) : Promise.resolve(),
    ]);
}

// ====================================================================================================
// SSE PUSH
// ====================================================================================================
// The /stream endpoint pushes a small notification whenever a conversation or message changes.
// On each push the client makes targeted refresh calls rather than a full blind poll.

let _sseReconnectTimer = null;
let _deleteRefreshTimer = null;

function _connectSSE() {
    if (_sse) { try { _sse.close(); } catch (_) {} }
    _sse = new EventSource("/stream");

    _sse.onmessage = async e => {
        try {
            const ev = JSON.parse(e.data);
            const cid = Number(ev.conversation_id);

            if (ev.type === "conv_deleted") {
                removeConversations([cid]);
                clearTimeout(_deleteRefreshTimer);
                _deleteRefreshTimer = setTimeout(loadConversations, 150);
                return;
            }

            // For all other events: reload the conversation list (status/subject may have changed)
            // and reload the detail panel if the affected conversation is currently selected.
            void loadConversations();
            if (cid === _selectedId) await selectConversation(cid);
        } catch (_) {}
    };

    _sse.onerror = () => {
        // On error, close and reconnect after 3 seconds so a KC restart heals automatically.
        try { _sse.close(); } catch (_) {}
        _sse = null;
        if (_sseReconnectTimer) clearTimeout(_sseReconnectTimer);
        _sseReconnectTimer = setTimeout(_connectSSE, 3000);
    };
}

function toggleAuto() {
    const on = document.getElementById("chk-auto").checked;
    if (on) {
        _connectSSE();
        if (!_autoInterval) _autoInterval = setInterval(refreshAll, AUTO_REFRESH_MS);
    } else {
        clearTimeout(_sseReconnectTimer);
        if (_sse)          { try { _sse.close(); } catch (_) {} _sse = null; }
        if (_autoInterval) { clearInterval(_autoInterval); _autoInterval = null; }
    }
}

// ====================================================================================================
// SHARED RETENTION
// ====================================================================================================

const RETENTION_URL = "/api/maintenance/retention";

function setRetentionBusy(busy) {
    _retentionBusy = busy;
    const select = document.getElementById("retention-days");
    select.value = _retentionDays === null ? "" : String(_retentionDays);
    select.disabled = busy || _retentionDays === null;
    document.getElementById("btn-cleanup").disabled = select.disabled;
    const label = document.querySelector(".meta-protected-until");
    if (label && _selectedConv) label.textContent = _protectUntilLabel(_selectedConv);
}

async function readRetention() {
    const resp = await fetch(RETENTION_URL, { cache: "no-store" });
    return applyRetention(resp);
}

async function applyRetention(resp) {
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const policy = await resp.json();
    if (![1, 3, 7, 30].includes(policy.days)) throw new Error("Invalid retention period.");
    _retentionDays = policy.days;
    return policy;
}

async function loadRetention() {
    if (_retentionBusy) return;
    setRetentionBusy(true);
    try {
        await readRetention();
    } catch (e) {
        _retentionDays = null;
        console.warn("Retention unavailable:", e);
    } finally {
        setRetentionBusy(false);
    }
}

async function saveRetention(event) {
    const days = Number(event.target.value);
    if (_retentionBusy || ![1, 3, 7, 30].includes(days)) return;
    setRetentionBusy(true);
    try {
        const resp = await fetch(RETENTION_URL, {
            method: "PATCH",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ days }),
        });
        if (!resp.ok) throw new Error(`HTTP ${resp.status}: ${await resp.text()}`);
        await applyRetention(resp);
    } catch (e) {
        await window.kcuiAlert("Retention update failed", e.message);
    } finally {
        setRetentionBusy(false);
    }
}

async function cleanupNow() {
    if (_retentionBusy) return;
    setRetentionBusy(true);
    try {
        const { days, candidates, protected_count } = await readRetention();
        const summary = `Inactive for ${days} day${days === 1 ? "" : "s"} or longer: ${candidates.length} eligible, ${protected_count} protected and excluded.`;
        if (!candidates.length) {
            await window.kcuiAlert("Nothing to clean up", summary);
            return;
        }
        const preview = candidates.map(c =>
            `#${c.id} [${c.channel_type}] ${String(c.subject || "(no subject)").replace(/\s+/g, " ")}`
        ).join("\n");
        const ok = await confirmDeletion(
            "Clean up conversations?",
            `${summary}\n\n${preview}`,
            `Delete ${candidates.length}`,
        );
        if (!ok) return;
        const resp = await fetch(`${RETENTION_URL}/cleanup`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ days, ids: candidates.map(c => c.id) }),
        });
        if (!resp.ok) throw new Error(`HTTP ${resp.status}: ${await resp.text()}`);
        const { deleted_count, deleted_ids } = await resp.json();
        removeConversations(deleted_ids);
        await refreshAll();
        await window.kcuiAlert("Cleanup complete", `Deleted ${deleted_count} of ${candidates.length} conversations.`);
    } catch (e) {
        await window.kcuiAlert("Cleanup failed", e.message);
    } finally {
        setRetentionBusy(false);
    }
}
