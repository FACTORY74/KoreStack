"use strict";

import { kcuiConfirm } from "/ui-elements/assets/js/dialogs.js";
import { chatBrief, examples, proposal, taskRequest } from "./task_brief.js";

const byId   = id => document.getElementById(id);
const key    = location.pathname.split("/")[2];
const api    = "/api/tasks" + (key ? "/" + encodeURIComponent(key) : "");
const stamp  = value => new Date(value * 1000).toLocaleString();
let busy     = false;
let previous = "";
let inFlight = false;
let revision = 0;
let terminal = false;
let events   = [];
let current;
let previewRequest = 0;
const statuses = new Map();
const terminalStates = ["completed", "cancelled", "failed"];

function add(parent, tag, text, style = "") {
    const node = document.createElement(tag);
    node.textContent = text;
    node.className   = style;
    parent.append(node);
    return node;
}

async function request(url, data, method = data ? "POST" : "GET") {
    const options = {cache: "no-store"};
    if (method !== "GET") options.method = method;
    if (data) {
        options.headers = {"Content-Type": "application/json"};
        options.body = JSON.stringify(data);
    }
    const response = await fetch(url, options);
    if (response.status === 204) return null;
    const result = await response.json();
    if (!response.ok) {
        const detail = result.detail;
        throw new Error(Array.isArray(detail) ? detail.map(e => e.msg).join(", ") : detail);
    }
    return result;
}

function badge(parent, task) {
    add(parent, "span", task.status, "badge " + task.status);
    add(parent, "small", task.kind === "demo" ? "File test" : task.organization?.strategy || task.mode || "Agent");
}

function renderPlan(task) {
    const panel = byId("plan");
    panel.replaceChildren();
    add(panel, "h2", "Current plan");
    if (task.organization?.strategy) add(panel, "p", `Strategy: ${task.organization.strategy}`);
    if (task.batch_items?.length) {
        add(panel, "p", `Processed ${Object.keys(task.batch_results || {}).length} of ${task.batch_items.length} items`);
    }
    if (!task.plan || !task.plan.length) {
        add(panel, "p", "No detailed plan recorded.");
        return;
    }
    const list = add(panel, "ol", "", "plan-list");
    for (const item of task.plan) {
        const row = add(list, "li", "", "plan-item");
        add(row, "span", item.status, "badge " + item.status);
        add(row, "strong", item.title);
        if (item.success_measure) add(row, "p", "Success measure: " + item.success_measure);
        if (item.depends_on && item.depends_on.length) add(row, "p", "Depends on: " + item.depends_on.join(", "));
        if (item.required_tools && item.required_tools.length) add(row, "p", "Tools: " + item.required_tools.join(", "));
        if (item.work_product) add(row, "p", "Work product: " + item.work_product);
        if (item.evidence) add(row, "p", "Evidence: " + item.evidence);
    }
    if (task.plan_history && task.plan_history.length > 1) {
        const history = add(panel, "details", "", "plan-history");
        add(history, "summary", `Plan revisions (${task.plan_history.length})`);
        for (const revision of task.plan_history.slice(0, -1).reverse()) {
            add(history, "h3", `Cycle ${revision.cycle}`);
            const oldPlan = add(history, "ul", "", "plan-list");
            for (const item of revision.steps || []) {
                add(oldPlan, "li", `${item.status}: ${item.title}`);
            }
        }
    }
}

function renderOrganization(task) {
    const panel = byId("organization");
    panel.replaceChildren();
    add(panel, "h2", "Task organization");
    const organization = task.organization;
    if (!organization) {
        add(panel, "p", "A task organization checkpoint has not been saved yet.");
        return;
    }
    add(panel, "p", organization.task_summary);
    add(panel, "p", "Deliverable: " + organization.deliverable);
    add(panel, "h3", "Acceptance checks");
    const checks = add(panel, "ul", "");
    for (const check of organization.acceptance_checks || []) add(checks, "li", check);
    add(panel, "h3", "Relevant tools");
    add(panel, "p", (organization.relevant_tools || []).join(", ") || "No external tools identified");
    add(panel, "p", "Tool strategy: " + organization.tool_strategy);
    add(panel, "p", "Working Data strategy: " + organization.working_data_strategy);
    add(panel, "h3", "Approach exploration");
    const results = new Map((task.exploration_results || []).map(result => [result.branch_id, result]));
    const branches = task.exploration_plan || [];
    if (!branches.length) {
        add(panel, "p", "No exploration branches recorded.");
    }
    const list = add(panel, "ol", "", "plan-list");
    for (const branch of branches) {
        const row = add(list, "li", "", "plan-item");
        const result = results.get(branch.id);
        add(row, "span", result ? result.verdict : "pending", "badge " + (result ? result.verdict : "pending"));
        add(row, "strong", `${branch.approach} (${branch.id})`);
        add(row, "p", "Hypothesis: " + branch.hypothesis);
        add(row, "p", "Test: " + branch.test_method);
        add(row, "p", "Success measure: " + branch.success_measure);
        if (branch.required_tools && branch.required_tools.length) {
            add(row, "p", "Required tools: " + branch.required_tools.join(", "));
        }
        if (result) {
            add(row, "p", "Outcome: " + result.outcome);
            add(row, "p", "Criteria fit: " + result.criteria_fit);
            for (const ref of result.evidence_refs || []) {
                add(row, "p", `Evidence (${ref.kind}): ${ref.reference} · ${ref.supports}`);
            }
        }
        const session = "task_" + task.id +
            (task.run_number > 1 ? "_run_" + task.run_number : "") +
            "_branch_" + branch.id;
        const link = add(row, "a", "Open branch conversation ↗");
        link.href = "/?session_id=" + encodeURIComponent(session);
    }
    if (task.exploration_decision) {
        add(panel, "h4", "Selected approach: " + task.exploration_decision.selected_branch_id);
        add(panel, "p", "Comparison: " + task.exploration_decision.comparison);
        add(panel, "p", "Selection rationale: " + task.exploration_decision.selection_rationale);
    } else if (branches.length && branches.every(branch => results.has(branch.id))) {
        add(panel, "p", "Branch comparison is the next checkpoint.");
    }
}

function renderArchivedExploration(parent, run) {
    const branches = run.exploration_plan || [];
    if (!branches.length) return;
    add(parent, "h4", "Exploration branches");
    const results = new Map((run.exploration_results || []).map(result => [result.branch_id, result]));
    for (const branch of branches) {
        const result = results.get(branch.id);
        add(parent, "p", `${branch.id}: ${branch.approach} · ${result ? result.verdict + ": " + result.outcome : "no result"}`);
    }
    if (run.exploration_decision) {
        add(parent, "p", `Selected ${run.exploration_decision.selected_branch_id}: ${run.exploration_decision.selection_rationale}`);
    }
}

function taskConversationSession(task) {
    let session = "task_" + task.id +
        (task.run_number > 1 ? "_run_" + task.run_number : "");
    if (!task.organization || task.exploration_decision) return session;
    const completed = new Set((task.exploration_results || []).map(result => result.branch_id));
    const branch = (task.exploration_plan || []).find(item => !completed.has(item.id));
    if (branch) session += "_branch_" + branch.id;
    return session;
}

function renderArchivedPlan(parent, run) {
    const details = add(parent, "details", "", "plan-history");
    add(details, "summary", `Run ${run.run_number} plan history`);
    if (run.run_setup) {
        add(details, "p", `Objective: ${run.run_setup.objective}`);
        add(details, "p", `Success criteria: ${run.run_setup.criteria}`);
    }
    if (run.organization) {
        add(details, "p", `Deliverable: ${run.organization.deliverable}`);
        add(details, "p", `Relevant tools: ${(run.organization.relevant_tools || []).join(", ") || "None identified"}`);
    }
    renderArchivedExploration(details, run);
    const revisions = run.plan_history || [];
    for (const revision of [...revisions].reverse()) {
        add(details, "h4", `Cycle ${revision.cycle} revision`);
        const list = add(details, "ul", "", "plan-list");
        for (const item of revision.steps || []) {
            add(list, "li", `${item.status}: ${item.title}${item.evidence ? " · " + item.evidence : ""}`);
        }
    }
    if (run.plan && run.plan.length) {
        add(details, "h4", "Final plan");
        const list = add(details, "ul", "", "plan-list");
        for (const item of run.plan) {
            add(list, "li", `${item.status}: ${item.title}${item.evidence ? " · " + item.evidence : ""}`);
        }
    }
}

function renderAttempts(task) {
    const panel = byId("attempts");
    panel.replaceChildren();
    add(panel, "h2", "Approaches and outcomes");
    if ((!task.attempts || !task.attempts.length) && (!task.run_history || !task.run_history.length)) {
        add(panel, "p", "No approaches recorded yet.");
        return;
    }
    for (const attempt of (task.attempts || []).slice(-10).reverse()) {
        const row = add(panel, "article", "", "entry");
        add(row, "strong", `Cycle ${attempt.cycle}: ${attempt.approach}`);
        if (attempt.alternatives_considered && attempt.alternatives_considered.length) {
            add(row, "p", "Alternatives considered: " + attempt.alternatives_considered.join("; "));
        }
        if (attempt.selection_rationale) add(row, "p", "Selection rationale: " + attempt.selection_rationale);
        add(row, "p", "Action: " + attempt.action);
        add(row, "p", "Outcome: " + attempt.outcome);
        add(row, "p", "Lesson: " + attempt.lesson);
        for (const ref of attempt.evidence_refs || []) {
            add(row, "p", `Evidence (${ref.kind}): ${ref.reference} · ${ref.supports}`);
        }
    }
    if (task.run_history && task.run_history.length) {
        const history = add(panel, "details", "", "plan-history");
        add(history, "summary", `Earlier runs (${task.run_history.length})`);
        for (const run of [...task.run_history].reverse()) {
            add(history, "h3", `Run ${run.run_number} · ${run.status}`);
            if (run.summary) add(history, "p", run.summary);
            renderArchivedPlan(history, run);
            for (const review of (run.review_history || []).slice(-5).reverse()) {
                const row = add(history, "article", "", "entry");
                add(row, "strong", `Cycle ${review.cycle}: independent review ${review.verdict}`);
                if (review.findings && review.findings.length) add(row, "p", review.findings.join("; "));
            }
            for (const attempt of (run.attempts || []).slice(-5).reverse()) {
                const row = add(history, "article", "", "entry");
                add(row, "strong", `Cycle ${attempt.cycle}: ${attempt.approach}`);
                if (attempt.alternatives_considered && attempt.alternatives_considered.length) {
                    add(row, "p", "Alternatives: " + attempt.alternatives_considered.join("; "));
                }
                if (attempt.selection_rationale) add(row, "p", "Selection rationale: " + attempt.selection_rationale);
                add(row, "p", "Outcome: " + attempt.outcome);
                add(row, "p", "Lesson: " + attempt.lesson);
                for (const ref of attempt.evidence_refs || []) {
                    add(row, "p", `Evidence (${ref.kind}): ${ref.reference} · ${ref.supports}`);
                }
            }
        }
    }
}

function overview(tasks) {
    const list = byId("list");
    list.replaceChildren();
    byId("count").textContent = tasks.length;
    if (!tasks.length) add(list, "p", "No tasks yet. Start with an outcome or choose an example.");
    for (const task of tasks) {
        const item = add(list, "div", "", "task-row");
        const row = add(item, "a", "", "row");
        row.href  = "/tasks/" + task.id;
        badge(row, task);
        add(row, "strong", task.objective.slice(0, 180));
        if (task.activity) add(row, "small", task.activity.slice(0, 180));
        add(row, "small", `Run ${task.run_number || 1} · Cycle ${task.cycles} of ${task.max_cycles} · Updated ${stamp(task.updated)}`);
        const remove = add(item, "button", "Delete", "kcui-btn kcui-btn-sm");
        remove.disabled = ["running", "pausing"].includes(task.status);
        if (remove.disabled) remove.title = "Wait for the current work session to stop before deleting.";
        remove.onclick = async () => deleteTask(task);
    }
}

function duration(seconds) {
    const total = Math.max(0, Math.floor(seconds));
    const hours = Math.floor(total / 3600);
    return `${hours ? hours + "h " : ""}${Math.floor(total / 60) % 60}m ${total % 60}s`;
}

function editorLink(link, base, networkId) {
    link.hidden = true;
    if (!base) return;
    const origin = new URL(base, location.href);
    if (!["http:", "https:"].includes(origin.protocol)) return;
    const url = new URL("/ui", origin);
    if (networkId) url.searchParams.set("network_id", networkId);
    link.href = url.href;
    link.hidden = false;
}

function renderBudget() {
    if (!current) return;
    const {task, received} = current;
    const now = Date.now() / 1000;
    const expired = task.deadline != null && now >= task.deadline;
    byId("extension").hidden = expired || (!["paused", "blocked", "sleeping", "pending"].includes(task.status) &&
        !(task.status === "failed" && task.limit_reached));
    const elapsed = (terminalStates.includes(task.status) ? task.updated : now) - (task.run_started || task.created);
    const active = (task.active_seconds || 0) + (task.active_since != null ? now - received : 0);
    const tokens = task.max_total_tokens == null ? "" :
        ` · ${Math.max(0, task.max_total_tokens - (task.tokens_used || 0)).toLocaleString()} tokens`;
    byId("remaining").textContent = [
        task.mode ? `Elapsed: ${duration(elapsed)} · Active processing: ${duration(active)}` : `Legacy run · Elapsed: ${duration(elapsed)}`,
        `Remaining: ${duration(task.minutes * 60 - (task.mode ? active : elapsed))} ${task.mode ? "active" : "elapsed"} · ${Math.max(0, task.max_cycles - task.cycles)} cycles${tokens}`,
        task.deadline && `Deadline: ${stamp(task.deadline)}${expired ? " (expired)" : ""}`,
        expired && !["completed", "cancelled"].includes(task.status) && "Create a new task with a future deadline to continue.",
    ].filter(Boolean).join("\n");
}

async function viewOutput(path) {
    const generation = ++previewRequest;
    byId("preview").hidden = false;
    byId("filename").textContent = path;
    const content = byId("contents");
    content.textContent = "Loading…";
    content.focus();
    try {
        const response = await fetch(api + "/output?path=" + encodeURIComponent(path), {cache: "no-store"});
        if (!response.ok) throw new Error((await response.json()).detail || "Preview unavailable");
        const text = await response.text();
        if (generation === previewRequest) content.textContent = text;
    } catch (error) {
        if (generation === previewRequest) content.textContent = error.message;
    }
}

function expiredLegacyRun(task) {
    return !task.mode && Date.now() / 1000 >= (task.run_started || task.created) + task.minutes * 60;
}

function renderOutcome(task) {
    const panel = byId("inspection");
    const operations = [...(task.operations || [])].reverse();
    const latest = operations.find(op => op.status === "completed" && op.path);
    panel.replaceChildren();
    badge(panel, task);
    add(panel, "h1", task.objective);
    if (task.status === "blocked") {
        add(panel, "h2", "Decision required", "blocked");
        add(panel, "p", [...new Set([task.activity, task.summary, task.next_action, ...(task.unmet_criteria || [])].filter(Boolean))].join("\n"));
        add(panel, "p", `Last verified output: ${latest?.path || task.completion_evidence || "None recorded"}`);
        add(panel, "p", expiredLegacyRun(task)
            ? "This legacy run exceeded its elapsed time limit. Re-try from start uses the new worker and preserves existing files."
            : "Answer below and choose Resume to continue from saved progress. Re-try starts a new run.");
    } else {
        add(panel, "h2", terminalStates.includes(task.status) ? "Result" : "Currently");
        const pending = operations.find(op => op.status === "pending");
        let activity = task.activity || task.next_action || task.summary || "Waiting for the first step.";
        if (task.status === "completed") activity = task.completion_evidence || task.summary || task.activity;
        if (task.status === "running" && pending) activity = [pending.tool, pending.reference].filter(Boolean).join(" · ");
        add(panel, "p", activity);
        if (task.status === "sleeping") add(panel, "p", "Next check: " + stamp(task.due));
    }
    if (task.timeout_review_required) add(panel, "p", "Review the log and side effects. Describe your findings before resuming.", "blocked");
    if (task.observation) add(panel, "p", "Last observation: " + task.observation);
    if (task.note) add(panel, "p", "Current instructions: " + task.note);
    const denied = operations.find(op => op.status === "failed" && op.summary?.includes("Explicit permission required"));
    const approval = byId("approval");
    approval.hidden = !denied || terminalStates.includes(task.status) || operations.find(op => op.tool === denied.tool) !== denied;
    if (!approval.hidden) {
        approval.textContent = `Review the destination and content before authorising this external action. To approve, enter this on a standalone instruction line:\napprove: ${denied.tool}`;
    }

    const outputs = byId("outputs");
    outputs.replaceChildren();
    add(outputs, "h2", "Deliverables");
    if (task.deliverable || task.organization?.deliverable) add(outputs, "p", task.deliverable || task.organization.deliverable);
    if (!task.outputs?.length) add(outputs, "p", task.folder || "No saved files available for preview.");
    for (const path of task.outputs || []) {
        const row = add(outputs, "div", "", "actions output");
        add(row, "strong", path);
        add(row, "button", "View output", "kcui-btn kcui-btn-sm").onclick = () => viewOutput(path);
    }
    if (!task.outputs?.includes(byId("filename").textContent)) byId("preview").hidden = true;

    const progress = byId("progress");
    progress.replaceChildren();
    if (task.plan?.length || task.batch_items?.length) add(progress, "h2", "Progress");
    if (task.batch_items?.length) {
        const done = Object.keys(task.batch_results || {}).length;
        add(progress, "p", `${done} / ${task.batch_items.length} items processed`);
    }
    for (const step of task.plan || []) {
        const row = add(progress, "div", "");
        add(row, "span", step.status.replaceAll("_", " "), "badge " + step.status);
        add(row, "span", step.title);
    }
    const activity = byId("activity");
    activity.replaceChildren();
    for (const op of operations.slice(0, 12)) {
        const row = add(activity, "div", "", "entry");
        add(row, "time", stamp(op.at));
        add(row, "strong", `${op.tool} · ${op.status}`);
        add(row, "p", [op.summary, op.reference].filter(Boolean).join("\n"));
    }
    if (!operations.length) {
        for (const event of task.events.slice(0, 5)) {
            const row = add(activity, "div", "", "entry");
            add(row, "time", stamp(event.at));
            add(row, "span", event.message);
        }
    }
    byId("network-result").hidden = !task.network_result;
    byId("network-data").textContent = JSON.stringify(task.network_result, null, 2);
    const networkId = task.network_id || task.network_result?.network_id;
    for (const id of ["source-editor", "editor"]) {
        editorLink(byId(id), window.__koreSuiteUrls?.koreagentnetwork, networkId);
    }
    byId("proposal").hidden = task.status !== "completed" || task.kind !== "agent" || Boolean(task.workspace);
    if (!byId("proposal").hidden && byId("procedure").dataset.run !== String(task.run_number)) {
        byId("procedure").dataset.run = String(task.run_number);
        byId("procedure").value = proposal(task);
        byId("copy-status").textContent = "";
    }
    current = {task, received: Date.now() / 1000};
    renderBudget();
}

let workCursor = 0;
let workFilter = "";
let workVersion = 0;

function renderWork(page) {
    const list = byId("work-items");
    const open = new Set([...list.querySelectorAll("details[open]")].map(el => el.dataset.id));
    list.replaceChildren();
    byId("work-counts").textContent = Object.entries(page.counts).map(([state, n]) => n + " " + state).join(" · ");
    const quality = byId("work-quality");
    quality.hidden = !page.metrics;
    if (page.metrics) {
        const m = page.metrics;
        quality.textContent = [m.reviewed + " reviewed", m.grounded + " with source quotes",
            m.unknown + " unresolved", m.revisions + " targeted revisions",
            (m.reviewed_per_1000 ?? "–") + " reviews per 1,000 tokens",
            (m.grounded_per_1000 ?? "–") + " cited findings per 1,000 tokens",
            (m.resolved_per_1000 ?? "–") + " corrected reviews per 1,000 tokens"].join(" · ");
    }
    if (!page.items.length) add(list, "p", "No matching items.");
    for (const item of page.items) {
        const row = add(list, "details", "");
        row.dataset.id = String(item.id);
        row.open = open.has(row.dataset.id);
        add(row, "summary", "#" + item.id + " · " + item.state + " · " + (item.source || item.purpose));
        if (item.dependencies) add(row, "small", "Uses items " + item.dependencies);
        if (item.problem) add(row, "p", item.problem, "blocked");
        if (item.draft) add(row, "pre", (item.kind === "final" ? "Pending review\n" : "Saved draft\n") + item.draft);
        if (item.content) {
            let content = item.content;
            if (page.metrics && !["source", "final"].includes(item.kind)) {
                content = JSON.stringify(JSON.parse(content), null, 2);
            }
            add(row, "pre", "Version " + item.version + "\n" + content);
        }
        if (item.evidence) add(row, "blockquote", item.evidence);
        if (["paused", "blocked", "completed"].includes(current.task.status)
                && !(item.state === "accepted" && ["outline", "source"].includes(item.kind))) {
            const button = add(row, "button", "Reopen this branch", "kcui-btn kcui-btn-sm");
            button.onclick = () => submit(api + "/workspace/" + item.id + "/retry", {});
        }
    }
    byId("work-next").hidden = !page.more;
    byId("work-next").onclick = () => { workCursor = page.items.at(-1).id; loadWork(); };
}

async function loadWork() {
    const version = ++workVersion;
    try {
        const data = await request(api + "/workspace?after=" + workCursor + "&" + workFilter);
        if (version === workVersion) renderWork(data);
    } catch (error) {
        byId("error").textContent = error.message;
    }
}

function detail(task) {
    renderOutcome(task);
    byId("work-board").hidden = !task.workspace;
    if (task.workspace) {
        byId("work-kind").hidden = !task.contract;
        const checks = byId("work-checks");
        checks.replaceChildren();
        checks.hidden = !task.contract;
        if (task.contract) {
            add(checks, "strong", "Acceptance checks");
            add(checks, "p", task.contract.rule);
            const list = add(checks, "ol", "");
            for (const check of task.contract.checks) add(list, "li", check);
        }
        byId("work-filter").onsubmit = event => {
            event.preventDefault();
            workCursor = 0;
            workFilter = new URLSearchParams({
                query: byId("work-query").value,
                state: byId("work-state").value,
                kind: task.contract ? byId("work-kind").value : "",
            }).toString();
            loadWork();
        };
        if (workCursor || workFilter) loadWork();
        else renderWork(task.workspace);
    }
    const panel   = byId("metadata");
    const actions = byId("controls");
    const history = byId("history");
    byId("plan").replaceChildren();
    byId("attempts").replaceChildren();
    panel.replaceChildren();
    actions.replaceChildren();
    history.replaceChildren();
    if (task.kind === "demo") {
        const bar = add(byId("progress"), "progress", "");
        bar.max   = 10;
        bar.value = task.events.filter(e => e.event === "Checkpoint").length;
        bar.setAttribute("aria-label", "Files verified");
    }
    const fields = add(panel, "dl", "");
    function field(label, value) {
        if (!value) return;
        add(fields, "dt", label);
        add(fields, "dd", value);
    }
    field("Success criteria", task.criteria);
    field("Created", stamp(task.created));
    if (task.first_output_at) field("Time to first output", duration(task.first_output_at - (task.run_started || task.created)));
    field("Run", String(task.run_number || 1));
    field("Cycles", `${task.cycles} / ${task.max_cycles} · ${task.interval}s between steps`);
    field(
        "Token budget",
        task.max_total_tokens == null
            ? "Not set for this task"
            : `${(task.tokens_used || 0).toLocaleString()} / ${task.max_total_tokens.toLocaleString()} tokens`,
    );
    field(task.mode ? "Active time limit" : "Elapsed time limit", `${task.minutes} minutes`);
    if (task.prompt_tokens_used != null) field("Input / output tokens", `${task.prompt_tokens_used.toLocaleString()} / ${(task.completion_tokens_used || 0).toLocaleString()}`);
    field("Monitor", task.watch_feed ? "KoreFeed incoming entries" : task.watch_path);
    field("Notifications", task.notify ? "Enabled while this page is open" : "Off");
    if (task.criteria_met !== null && task.criteria_met !== undefined) {
        field("Criteria check", task.criteria_met ? "Met" : "Not verified");
    }
    field("Completion evidence", task.completion_evidence);
    field("Latest quality review", task.quality_review);
    if (task.reviewer_verdict) {
        field(
            "Separate completion review",
            task.reviewer_verdict + (task.reviewer_findings && task.reviewer_findings.length
                ? "\n" + task.reviewer_findings.join("\n")
                : ""),
        );
    }
    if (task.unmet_criteria && task.unmet_criteria.length) field("Unmet criteria", task.unmet_criteria.join("\n"));
    field("Recoveries", String(task.recoveries));
    field("Current retries", String(task.retries));
    if (task.timeout_review_required) {
        field("Interruption", "A work session timed out or was interrupted. Review logs and side effects before resuming.");
    }
    field("Output folder", task.folder);
    field("Checkpoint", task.summary);
    if (task.summary !== task.activity) field("Last event", task.activity);
    field("Instructions", task.note);
    field(
        "Saved initial setup",
        task.initial_state
            ? "Original objective, criteria and limits are preserved for Re-try from start."
            : "Not captured on this legacy task; its current setup will be used as the retry baseline.",
    );
    if (!["completed", "cancelled", "failed"].includes(task.status)) field("Next action", task.next_action);
    if (task.status === "sleeping") field("Next wake-up", stamp(task.due));
    if (task.workspace) {
        field("Snapshot source", task.source_path || "Task brief only");
        field("Current item", task.current_item);
    } else if (task.kind === "agent") {
        const link = add(byId("inspection"), "a", "Open task conversation ↗");
        link.href  = "/?session_id=" + encodeURIComponent(taskConversationSession(task));
        renderOrganization(task);
        renderPlan(task);
        renderAttempts(task);
    }
    add(panel, "hr", "");
    const resume = ["paused", "blocked"].includes(task.status);
    const reopen = ["completed", "cancelled", "failed", "blocked"].includes(task.status);
    byId("notes").hidden = task.kind !== "agent";
    byId("instruction-label").textContent = resume ? "Answer or instructions for resuming" :
        reopen ? "Optional instructions for a new run" : "New instructions (replace the current note at the next step)";
    function button(label, action) {
        const b = add(actions, "button", label, "kcui-btn");
        b.onclick = async () => {
            if (action === "cancel" && !await kcuiConfirm(
                "Cancel persistent task?",
                "Cancel this task permanently? An active step may finish.",
                {confirmLabel: "Cancel"},
            )) return;
            if (action === "reopen" && !await kcuiConfirm(
                "Re-try from start?",
                "This archives the current run and restores the saved objective, criteria and limits. Existing output files are preserved; optional instructions below apply to the new run.",
                {confirmLabel: "Re-try from start"},
            )) return;
            if (action === "delete") return deleteTask(task);
            const note = ["resume", "reopen", "steer"].includes(action) ? byId("note").value.trim() : "";
            if (!note && (action === "steer" || (action === "resume" && task.timeout_review_required))) {
                byId("error").textContent = "Enter instructions before continuing.";
                return byId("note").focus();
            }
            submit(api + "/" + action, {note});
        };
    }
    if (["running", "pausing"].includes(task.status)) add(byId("inspection"), "p", "Pause and cancel take effect between steps.");
    if (resume && !expiredLegacyRun(task)) button("Resume", "resume");
    if (task.source_path && (resume || task.status === "completed")) {
        button("Check for source changes", "refresh-sources");
    }
    if (task.kind === "agent" && !resume && !terminalStates.includes(task.status)) {
        button(task.status === "sleeping" ? "Add instructions and wake" : "Add instructions", "steer");
    }
    if (reopen) button("Re-try from start", "reopen");
    if (task.status === "sleeping") button("Run now", "run");
    if (["pending", "sleeping", "running"].includes(task.status)) button("Pause", "pause");
    if (!["completed", "cancelled", "failed"].includes(task.status)) button("Cancel", "cancel");
    if (!["running", "pausing"].includes(task.status)) button("Delete task", "delete");
    for (const event of task.events) {
        const row = add(history, "div", "", "entry");
        add(row, "time", stamp(event.at));
        add(row, "strong", event.event + "\n");
        add(row, "span", event.message);
    }
}

function trackStatus(task) {
    const previousStatus = statuses.get(task.id);
    statuses.set(task.id, task.status);
    if (!task.notify || !previousStatus || previousStatus === task.status ||
        !["completed", "blocked", "failed"].includes(task.status) ||
        window.Notification?.permission !== "granted") return;
    try {
        const alert = new Notification("Persistent task " + task.status, {
            tag: "task-" + task.id, body: task.objective.slice(0, 120),
        });
        alert.onclick = () => {
            window.focus();
            if (!key) location.assign("/tasks/" + encodeURIComponent(task.id));
        };
    } catch {
        byId("error").textContent = "This browser cannot display task notifications.";
    }
}

async function refresh() {
    if (busy || (document.hidden && (current || previous) && window.Notification?.permission !== "granted")) return;
    if (inFlight) return;
    inFlight = true;
    const generation = revision;
    try {
        const query  = key ? "?after=" + (events[0]?.seq || 0) : "?summary=true";
        const result = await request(api + query);
        if (generation !== revision || busy) return;
        if (key && result) {
            events = result.events.concat(events);
            if (result.workspace) events = events.slice(0, 200);
            terminal = ["completed", "failed", "cancelled", "paused", "blocked"].includes(result.status);
            detail({...result, events});
            trackStatus(result);
        } else if (!key) {
            const version = JSON.stringify(result);
            if (previous !== version) overview(result);
            result.forEach(trackStatus);
            previous = version;
        }
        byId("live").textContent = "Live · " + new Date().toLocaleTimeString();
    } catch (err) {
        byId("live").textContent = err.message + " · Retrying";
    } finally {
        inFlight = false;
        if (generation !== revision && !busy) refresh();
    }
}

async function deleteTask(task) {
    const confirmed = await kcuiConfirm(
        "Delete persistent task?",
        `Delete "${task.objective.slice(0, 120)}" and its activity history? Generated output files will not be deleted.`,
        {confirmLabel: "Delete"},
    );
    if (!confirmed) return;
    submit("/api/tasks/" + encodeURIComponent(task.id), null, "DELETE");
}

async function submit(url, data, method = "POST") {
    if (busy) return;
    revision++;
    busy = true;
    byId("error").textContent = "";
    try {
        const result = await request(url, data, method);
        if (method === "DELETE") {
            if (key) location.assign("/tasks");
        } else if (!key) {
            if (data.notify) {
                try { sessionStorage.setItem("koreagent.started", result.id); } catch {}
            }
            location.assign("/tasks/" + result.id);
        } else if (data.note && byId("note").value.trim() === data.note) byId("note").value = "";
        else if (url.endsWith("/extend")) byId("extend").reset();
    } catch (err) {
        byId("error").textContent = err.message;
    } finally {
        busy = false;
        if (key && method !== "DELETE") refresh();
        else if (!key && method === "DELETE") refresh();
    }
}

function setupCreate() {
    const form = byId("create");
    const fields = form.elements;
    const presets = {
        quick: [30, 20, 100000], standard: [1440, 500, 2000000], extended: [4320, 500, 5000000],
    };
    byId("effort").onchange = event => {
        [fields.minutes.value, fields.max_cycles.value, fields.max_total_tokens.value] = presets[event.target.value];
    };
    byId("budgets").oninput = event => {
        if (event.target !== fields.interval) byId("effort").value = "custom";
    };
    const customDeliverable = byId("custom-deliverable");
    fields.deliverable.onchange = () => {
        customDeliverable.disabled = fields.deliverable.value !== "custom";
        byId("custom-format").hidden = customDeliverable.disabled;
    };
    fields.deliverable.onchange();
    fields.notify.onchange = () => { byId("notify-hint").hidden = fields.notify.value !== "on"; };
    fields.mode.onchange = () => {
        const workspace = fields.mode.value === "workspace";
        byId("monitor").hidden = fields.mode.value !== "monitor";
        byId("work-input").hidden = !workspace;
        fields.source_path.disabled = !workspace;
        fields.reasoning.disabled = !workspace;
        fields.max_cycles.max = workspace ? 100000 : 500;
    };
    fields.mode.onchange();
    fields.watch_feed.onchange = () => { fields.watch_path.disabled = fields.watch_feed.checked; };
    byId("load-networks").onclick = async event => {
        const button = event.currentTarget;
        const status = byId("network-status");
        button.disabled = true;
        status.textContent = "Loading…";
        try {
            const {networks, url} = await request("/api/task-networks");
            const select = fields.network_id;
            select.replaceChildren(new Option("None", ""));
            for (const network of networks) {
                select.add(new Option(network.title + (network.protected ? " (protected)" : ""), network.id));
            }
            byId("network-choice").hidden = !networks.length;
            status.textContent = networks.length ? "" : "No networks available.";
            if (url) {
                const link = add(status, "a", "Open Network editor ↗");
                select.onchange = () => editorLink(link, url, select.value);
                select.onchange();
                link.target = "_blank";
                link.rel = "noopener";
            }
        } catch (error) {
            status.textContent = error.message;
        } finally {
            button.disabled = false;
        }
    };
    function fill(brief) {
        for (const name of ["objective", "criteria", "constraints", "deliverable", "watch_path", "source_path"]) {
            fields[name].value = brief[name] || "";
        }
        customDeliverable.value = "";
        fields.deliverable.onchange();
        fields.mode.value = brief.mode || "auto";
        fields.reasoning.value = brief.reasoning || "auto";
        fields.watch_feed.checked = Boolean(brief.watch_feed);
        fields.watch_feed.onchange();
        fields.mode.onchange();
        fields.objective.focus();
    }
    if (location.hash === "#delegate") {
        try {
            const turns = JSON.parse(sessionStorage.getItem("koreagent.taskDraft"));
            sessionStorage.removeItem("koreagent.taskDraft");
            history.replaceState(null, "", "/tasks");
            if (!turns?.length) throw new Error();
            byId("heading").textContent = "Make persistent · Review your brief";
            byId("delegation").hidden = false;
            fill(chatBrief(turns));
        } catch {
            byId("error").textContent = "Chat draft unavailable. Return to Agent to make a new draft.";
        }
    }
    for (const example of examples) {
        const button = add(byId("examples"), "button", example.title, "kcui-btn kcui-btn-sm");
        button.onclick = async () => {
            if ((fields.objective.value || fields.criteria.value || fields.constraints.value) &&
                !await kcuiConfirm("Replace brief?", "Replace your outcome, constraints, checks, mode, monitored source and deliverable with this example?", {confirmLabel: "Replace"})) return;
            byId("heading").textContent = "New persistent task";
            byId("delegation").hidden = true;
            fill(example);
        };
    }
    form.onsubmit = async event => {
        event.preventDefault();
        try {
            const values = Object.fromEntries(new FormData(form));
            if (values.deliverable === "custom") {
                values.deliverable = customDeliverable.value.trim();
                if (!values.deliverable) throw new Error("Enter a custom deliverable.");
            }
            const data = taskRequest(values, fields.constraints.value);
            if (data.notify && (!window.Notification || await Notification.requestPermission() !== "granted")) {
                throw new Error("Enable browser notifications or set Notify me to Off before starting.");
            }
            await submit(api, data);
        } catch (error) {
            byId("error").textContent = error.message;
        }
    };
    byId("demo").onclick = () => submit(api, {kind: "demo", objective: "File test", criteria: "Verify files"});
}

function setupDetail() {
    try {
        if (sessionStorage.getItem("koreagent.started") === key) {
            statuses.set(key, "pending");
            sessionStorage.removeItem("koreagent.started");
        }
    } catch {}
    byId("close-preview").onclick = () => {
        previewRequest++;
        byId("preview").hidden = true;
        byId("contents").textContent = "";
    };
    byId("extend").onsubmit = async event => {
        event.preventDefault();
        const data = Object.fromEntries(Array.from(new FormData(event.target), ([name, value]) => [name, Number(value)]));
        if (!Object.values(data).some(Boolean)) {
            byId("error").textContent = "Enter at least one extra budget.";
            return;
        }
        if (await kcuiConfirm("Extend budget?", `Add ${data.minutes} active minutes, ${data.max_cycles} cycles and ${data.max_total_tokens.toLocaleString()} tokens?`, {confirmLabel: "Extend"})) {
            if (!byId("extension").hidden) submit(api + "/extend", data);
        }
    };
    byId("copy").onclick = async () => {
        const text = byId("procedure");
        try {
            await navigator.clipboard.writeText(text.value);
            byId("copy-status").textContent = "Copied.";
        } catch {
            text.select();
            byId("copy-status").textContent = "Copy the selected text manually.";
        }
    };
    byId("download").onclick = () => {
        const link = document.createElement("a");
        link.href = URL.createObjectURL(new Blob([byId("procedure").value], {type: "text/plain;charset=utf-8"}));
        link.download = "network-proposal.txt";
        link.click();
        setTimeout(() => URL.revokeObjectURL(link.href), 1000);
    };
    setInterval(renderBudget, 1000);
}

byId(key ? "detail" : "overview").hidden = false;
if (key) setupDetail();
else setupCreate();
async function poll() {
    await refresh();
    setTimeout(poll, terminal || document.hidden ? 15000 : 2000);
}
document.addEventListener("visibilitychange", refresh);
poll();
