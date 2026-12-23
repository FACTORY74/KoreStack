export const examples = [
    {
        title: "Plan a long investigation", mode: "workspace", reasoning: "proposal", deliverable: "Markdown report",
        objective: "Design a local experiment to find out why a daily news digest sometimes repeats stories. Consider retrieval, grouping, selection and reporting separately, then compare the explanations.",
        criteria: "Give a testable prediction for each explanation, describe the evidence needed and recommend an order for the tests. Clearly distinguish proposed tests from observed results.",
    },
    {
        title: "Compare launch providers", mode: "research", deliverable: "HTML report",
        objective: "Compare current European launch providers, launch costs and upcoming missions.",
        criteria: "Save a readable HTML report. Link to primary sources for each provider, date the estimates and mark unavailable prices explicitly.",
    },
    {
        title: "Build an AI digest", mode: "batch", deliverable: "HTML report",
        objective: "Use one snapshot of the AINews saved search. Save each article separately, then assemble a local briefing. Do not publish or send email.",
        criteria: "Verify ten distinct, relevant stories, each with exactly 300 visible summary words, a source link and date where available. Use distinct source URLs. Report a shortfall instead of padding.",
    },
    {
        title: "Diagnose a quiet feed", mode: "investigate", deliverable: "Markdown report",
        objective: "Identify feeds with no new articles in the last week and investigate why. Do not change settings.",
        criteria: "Compare last successful retrievals and recent errors. Cite observed evidence, distinguish hypotheses from findings and recommend a next step per feed.",
    },
    {
        title: "Watch mission news", mode: "monitor", deliverable: "Change summary", watch_feed: true,
        objective: "Watch incoming KoreFeed entries for a new ESA or NASA mission announcement. Stop on the first confirmed announcement.",
        criteria: "Report the mission, announcement date, source URL and what changed since the baseline. Ignore duplicates.",
    },
    {
        title: "Improve a report", mode: "optimise", deliverable: "Comparison report",
        objective: "Reduce the file size of report.html using reversible experiments on a copy. Preserve the original.",
        criteria: "Compare bytes before and after, verify unchanged text and links, and retain the copy only if it is smaller and passes both checks.",
    },
];

export function chatBrief(turns) {
    const objective = turns.at(-1);
    const constraints = turns.slice(0, -1).join("\n\n");
    const checks = turns.flatMap(text => text.split("\n"))
        .filter(line => /^\s*(?:acceptance checks?|success criteria|verify|must|ensure)\b/i.test(line));
    return {
        objective, constraints,
        criteria: checks.join("\n") || "Verify the requested outcome against the constraints above. Provide inspectable evidence and identify any unmet requirements.",
    };
}

export function taskRequest(fields, constraints, now = Date.now()) {
    const data = {...fields};
    data.objective = fields.objective.trim();
    if (!data.objective || !fields.criteria.trim()) throw new Error("Enter both an outcome and acceptance checks.");
    if (constraints.trim()) data.objective += "\n\nConstraints and context:\n" + constraints.trim();
    if (data.objective.length > 5000 || fields.criteria.length > 2000) {
        throw new Error("Shorten the outcome and constraints to 5,000 characters combined and the checks to 2,000.");
    }
    if (fields.deadline) {
        data.deadline = Math.floor(new Date(fields.deadline).getTime() / 1000);
        if (!(data.deadline > now / 1000)) throw new Error("Choose a future deadline.");
    } else delete data.deadline;
    data.notify = fields.notify === "on";
    data.watch_feed = fields.mode === "monitor" && fields.watch_feed === "on";
    data.watch_path = fields.mode === "monitor" && !data.watch_feed ? fields.watch_path.trim() : "";
    if (fields.mode !== "workspace") {
        delete data.source_path;
        delete data.reasoning;
    }
    for (const name of ["interval", "minutes", "max_cycles", "max_total_tokens"]) data[name] = Number(fields[name]);
    return data;
}

export function proposal(task) {
    const steps = (task.plan || []).filter(item => item.status === "completed")
        .map(item => [item.title, item.evidence].filter(Boolean).join(": "));
    const operations = (task.operations || []).filter(op => op.status === "completed")
        .map(op => [op.tool, op.summary, op.reference].filter(Boolean).join(" · "));
    return [
        "Agent Network proposal — review only",
        `Objective: ${task.objective}`,
        `Acceptance checks: ${task.criteria}`,
        "Procedure from the completed run:",
        ...steps.map((step, i) => `${i + 1}. ${step}`),
        ...operations.map(op => `- ${op}`),
        task.completion_evidence || task.summary,
        "Require approval and duplicate checks before publishing, sending or scheduling.",
    ].filter(Boolean).join("\n");
}
