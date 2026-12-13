"use strict";

import { kcuiConfirm } from "/ui-elements/assets/js/dialogs.js";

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
    add(parent, "small", task.kind === "demo" ? "File test" : "Agent");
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
        add(panel, "p", "Plan will be created during the organization preflight.");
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
        add(panel, "p", "Exploration branches have not been planned yet.");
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
    if (!tasks.length) add(list, "p", "No tasks yet. Start a task or try the ten-file test.");
    for (const task of tasks) {
        const item = add(list, "div", "", "task-row");
        const row = add(item, "a", "", "row");
        row.href  = "/tasks/" + task.id;
        badge(row, task);
        add(row, "strong", task.objective.slice(0, 180));
        add(row, "small", `Run ${task.run_number || 1} · Cycle ${task.cycles} of ${task.max_cycles} · Updated ${stamp(task.updated)}`);
        const remove = add(item, "button", "Delete", "kcui-btn kcui-btn-sm");
        remove.disabled = ["running", "pausing"].includes(task.status);
        if (remove.disabled) remove.title = "Wait for the current work session to stop before deleting.";
        remove.onclick = async () => deleteTask(task);
    }
}

function detail(task) {
    const panel   = byId("inspection");
    const actions = byId("controls");
    const history = byId("history");
    byId("plan").replaceChildren();
    byId("attempts").replaceChildren();
    panel.replaceChildren();
    actions.replaceChildren();
    history.replaceChildren();
    badge(panel, task);
    add(panel, "h1", task.objective);
    if (task.kind === "demo") {
        const bar = add(panel, "progress", "");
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
    field("Run", String(task.run_number || 1));
    field("Cycles", `${task.cycles} / ${task.max_cycles} · ${task.interval}s between steps`);
    field(
        "Token budget",
        task.max_total_tokens == null
            ? "Not set for this task"
            : `${(task.tokens_used || 0).toLocaleString()} / ${task.max_total_tokens.toLocaleString()} tokens`,
    );
    field("Time limit", stamp((task.run_started || task.created) + task.minutes * 60));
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
    if (task.kind === "agent") {
        const link = add(panel, "a", "Open task conversation ↗");
        link.href  = "/?session_id=" + encodeURIComponent(taskConversationSession(task));
        renderOrganization(task);
        renderPlan(task);
        renderAttempts(task);
    }
    add(panel, "hr", "");
    const resume = ["paused", "blocked"].includes(task.status);
    const reopen = ["completed", "cancelled", "failed", "blocked"].includes(task.status);
    byId("notes").hidden = !(resume || reopen) || task.kind !== "agent";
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
            submit(api + "/" + action, {note: ["resume", "reopen"].includes(action) ? byId("note").value : ""});
        };
    }
    if (["running", "pausing"].includes(task.status)) add(panel, "p", "Pause and cancel take effect between steps.");
    if (resume) button("Resume", "resume");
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

async function refresh() {
    if (busy || document.hidden) return;
    if (inFlight) return;
    inFlight = true;
    const generation = revision;
    try {
        const query  = key ? "?after=" + (events[0]?.seq || 0) : "?summary=true";
        const result = await request(api + query);
        if (generation !== revision || busy) return;
        if (key && result) {
            events = result.events.concat(events);
            terminal = ["completed", "failed", "cancelled", "paused", "blocked"].includes(result.status);
            detail({...result, events});
        } else if (!key) {
            const version = JSON.stringify(result);
            if (previous !== version) overview(result);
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
        } else if (!key) location.assign("/tasks/" + result.id);
        else byId("note").value = "";
    } catch (err) {
        byId("error").textContent = err.message;
    } finally {
        busy = false;
        if (key && method !== "DELETE") refresh();
        else if (!key && method === "DELETE") refresh();
    }
}

byId("create").onsubmit = event => {
    event.preventDefault();
    submit(api, Object.fromEntries(new FormData(event.target)));
};
byId("demo").onclick = () => submit(api, {kind: "demo", objective: "File test", criteria: "Verify files"});
byId(key ? "detail" : "overview").hidden = false;
async function poll() {
    await refresh();
    setTimeout(poll, terminal ? 15000 : 2000);
}
document.addEventListener("visibilitychange", refresh);
poll();
