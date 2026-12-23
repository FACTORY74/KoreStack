// Run with Node 24: node KoreUI/KoreAgent/tests/task_brief.mjs
import {chatBrief, proposal, taskRequest} from "../ui/task_brief.js";

function check(value, message) {
    if (!value) throw new Error(message);
}

const brief = chatBrief(["Keep the report local.", "Write a report.\nVerify every citation."]);
const fields = {
    objective: brief.objective, criteria: brief.criteria, mode: "monitor", watch_feed: "on",
    watch_path: "old/file", notify: "off", network_id: "source-1", deadline: "2030-01-02T12:00",
    minutes: "30", max_cycles: "20", max_total_tokens: "100000", interval: "60",
};
const request = taskRequest(fields, brief.constraints, 0);
check(request.objective.includes("Keep the report local.") && request.objective.startsWith("Write a report."),
    "Delegation must retain earlier constraints and lead with the current request.");
check(request.criteria === "Verify every citation.", "Explicit checks should replace generic acceptance guidance.");
check(request.watch_feed && !request.watch_path && request.notify === false && request.network_id === "source-1",
    "Selecting a feed must not submit an old file path, opt into notifications or lose network evidence.");
check(request.deadline === new Date(2030, 0, 2, 12).getTime() / 1000, "Deadline must be local time converted to Unix seconds.");
const changed = taskRequest({...fields, mode: "direct", deadline: ""}, "");
const workspace = taskRequest({...fields, mode: "workspace", source_path: "inputs", max_cycles: "20000"}, "", 0);
check(workspace.source_path === "inputs" && workspace.max_cycles === 20000 && !workspace.watch_feed, "Use workspace limits and source.");
check(!("source_path" in taskRequest({...fields, source_path: "hidden"}, "", 0)), "Only workspaces submit source files.");
check(!("reasoning" in taskRequest({...fields, reasoning: "proposal"}, "", 0)), "Hidden strategies must not leak.");
check(taskRequest({...fields, mode: "workspace", reasoning: "proposal"}, "", 0).reasoning === "proposal",
    "Preserve an explicit experiment design.");
check(!changed.watch_path && !changed.watch_feed && !("deadline" in changed), "Hidden monitor and unset deadline must not leak.");

const text = proposal({
    objective: "Digest", criteria: "Check sources",
    plan: [{status: "completed", title: "Verify"}, {status: "skipped", title: "Publish"}],
    operations: [{status: "completed", tool: "write"}, {status: "uncertain", tool: "send_mail"}],
});
check(text.includes("Verify") && text.includes("write") && !text.includes("Publish") && !text.includes("send_mail"),
    "The handoff should contain only successful steps and operations.");
