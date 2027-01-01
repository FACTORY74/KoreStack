import { initServiceShell } from "/ui-elements/assets/js/chrome.js";
import { initWorkspaceLayouts, resetWorkspaceLayout } from "/ui-elements/assets/js/workspace.js";

initServiceShell({
  currentService: "koredirect",
  urls: window.__koreSuiteUrls || {},
  appBarOptions: { brandLabel: "KoreDirect", overline: "Prompt testing" },
});

const $ = id => document.getElementById(id);
const input  = $("input");
const output = $("output");
const run    = $("run");
let kind     = "chat";
let models   = {};
let busy     = false;

initWorkspaceLayouts();
$("splitter").ondblclick = () => resetWorkspaceLayout("koredirect-main-v1");

for (const button of document.querySelectorAll(".wrap")) {
  const pane = $(button.getAttribute("aria-controls"));
  const key  = "koredirect.wrap." + pane.id;
  function setWrap(enabled) {
    const top = pane.scrollTop;
    pane.classList.toggle("nowrap", !enabled);
    if (pane === input) input.wrap = enabled ? "soft" : "off";
    button.classList.toggle("is-on", enabled);
    button.setAttribute("aria-pressed", String(enabled));
    pane.scrollTop = top;
  }
  let enabled = false;
  try { enabled = localStorage.getItem(key) === "true"; } catch {}
  setWrap(enabled);
  button.onclick = () => {
    enabled = !enabled;
    setWrap(enabled);
    try { localStorage.setItem(key, String(enabled)); } catch {}
  };
}

function status(text, error = false) {
  $("status").textContent = text;
  $("status").classList.toggle("error", error);
}

function controls() {
  for (const id of ["chat", "decision", "refresh", "clear", "advanced"]) $(id).disabled = busy;
  for (const field of [input, $("question"), $("json")]) field.readOnly = busy;
  run.disabled = busy || !models[kind];
  $("copy").disabled = busy || !output.textContent;
}

function reset() {
  output.textContent = "";
  $("stats").textContent = "";
  status("Ready");
  controls();
}

function select(mode) {
  kind = mode;
  const decision = mode === "decision";
  $("chat").setAttribute("aria-pressed", String(!decision));
  $("decision").setAttribute("aria-pressed", String(decision));
  $("questions").hidden = !decision;
  $("input-label").textContent = decision ? "Decision input" : "Prompt";
  input.placeholder = decision ? "Enter the text to evaluate…" : "Enter a prompt to test…";
  run.textContent = decision ? "Run decision" : "Run prompt";
  $("model").textContent = models[kind] || "Model unavailable. Check KoreLLM settings.";
  reset();
}

async function refresh() {
  busy = true;
  controls();
  try {
    const response = await fetch("/api/models", { cache: "no-store" });
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail);
    models = data;
    $("model").textContent = models[kind] || "Model unavailable. Check KoreLLM settings.";
    status("Ready");
  } catch (error) {
    models = {};
    $("model").textContent = "Offline";
    status(error.message, true);
  } finally {
    busy = false;
    controls();
  }
}

function requestBody() {
  if (!input.value.trim()) throw new Error("Enter text to run.");
  const body = { kind, text: input.value };
  if (kind === "decision") {
    if ($("advanced").checked) {
      body.questions = JSON.parse($("json").value);
    } else {
      const instructions = $("question").value;
      if (!instructions.trim()) throw new Error("Enter a yes / no question.");
      body.questions = { verdict: { type: "noul", instructions } };
    }
  }
  return body;
}

async function submit() {
  if (run.disabled) return;
  let body;
  try {
    body = requestBody();
  } catch (error) {
    status(error.message, true);
    return;
  }
  busy = true;
  reset();
  status("Running…");
  const start = performance.now();
  try {
    const response = await fetch("/api/run", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
    });
    if (!response.ok) {
      const { detail } = await response.json();
      throw new Error(Array.isArray(detail) ? detail[0].msg : detail);
    }
    const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
    let buffer = "";
    let result;
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      const events = (buffer + value).split("\n");
      buffer = events.pop();
      for (const line of events) {
        if (!line) continue;
        const event = JSON.parse(line);
        if (event.error) throw new Error(event.error);
        if (event.token) output.append(event.token);
        if (event.result) result = event.result;
      }
    }
    if (!result) throw new Error("The model connection closed before completion.");
    output.textContent = kind === "decision" ? JSON.stringify(result.answers, null, 2)
                                             : result.message?.content ?? result.response;
    models[kind] = result.model;
    $("model").textContent = result.model;
    const seconds = ((performance.now() - start) / 1000).toFixed(2);
    $("stats").textContent = [seconds + " s", result.prompt_tokens + " tokens in",
                              result.completion_tokens + " out"].join("  ·  ");
    status(result.finish_reason === "length" ? "Output limit reached" : "Complete");
  } catch (error) {
    status(error.message, true);
  } finally {
    busy = false;
    controls();
  }
}

input.oninput = () => { $("count").textContent = input.value.length.toLocaleString() + " characters"; };
$("chat").onclick     = () => select("chat");
$("decision").onclick = () => select("decision");
$("refresh").onclick  = refresh;
$("advanced").onchange = () => {
  const enabled = $("advanced").checked;
  $("question").hidden = enabled;
  $("json").hidden = !enabled;
  $("question-label").textContent = enabled ? "Named questions" : "Yes / no question";
  $("question-label").htmlFor = enabled ? "json" : "question";
  if (enabled && !$("json").value) {
    $("json").value = JSON.stringify({ verdict: { type: "noul", instructions: $("question").value } }, null, 2);
  }
};
$("clear").onclick = () => {
  input.value = $("question").value = $("json").value = "";
  input.oninput();
  if ($("advanced").checked) $("advanced").onchange();
  reset();
  input.focus();
};
$("copy").onclick = async () => {
  try {
    await navigator.clipboard.writeText(output.textContent);
    status("Copied");
  } catch {
    status("Clipboard unavailable. Select the output to copy it.", true);
  }
};
run.onclick = submit;
document.addEventListener("keydown", event => {
  if ((event.ctrlKey || event.metaKey) && event.key === "Enter") {
    event.preventDefault();
    submit();
  }
});
refresh();
